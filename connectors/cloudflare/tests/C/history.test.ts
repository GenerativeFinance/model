/** Versions over time: what was known when, and what later scans may not change. integration: mock */
import assert from "node:assert/strict";
import { test } from "node:test";
import { History, MemoryStore, Ownership, type HistoryOptions } from "../../inventory/history.ts";
import { mergeScans, narrowScope, runIncrement } from "../../inventory/increment.ts";
import { compareSnapshots } from "../../inventory/drift.ts";
import type { Adapter } from "../../inventory/scan.ts";
import type { Scope } from "../../inventory/scope.ts";
import { sealSnapshot, type Snapshot } from "../../inventory/snapshot.ts";
import { storageAdapter } from "../../storage/read/index.ts";
import { workersAdapter } from "../../workers/read/index.ts";
import { ACCOUNT_A, ACCOUNT_B, allowAll, demoCloud, EPOCH, fail, type FakeCloud, find, fixedClock, fullApprovals, scan, scopeA, seeded } from "./cloud.ts";

const HOUR = 3_600_000;
const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
const history = (extra: Partial<HistoryOptions> = {}): History => new History({ store: new MemoryStore(), maxAgeMs: 24 * HOUR, ...extra });
const read = async (cloud: FakeCloud, hours: number, scope: Scope = scopeA()): Promise<Snapshot> => (await scan({ cloud, scope, clock: fixedClock(EPOCH + hours * HOUR) })).snapshot;

/** Hour 0: as in the fixture. Hour 1: the queue moves faster. Hour 2: the queue read fails. Hour 3: the queue is gone. */
async function story(): Promise<{ log: History; first: Snapshot; queue: string; worker: string }> {
  const log = history();
  const cloud = demoCloud();
  const first = await read(cloud, 0);
  log.append(first);
  const [row] = cloud.rows("queues.list", ACCOUNT_A);
  row!["settings"] = { delivery_delay: 5, message_retention_period: 345600 };
  log.append(await read(cloud, 1));
  cloud.fault = ({ operation }) => (operation === "queues.list" ? fail("timeout") : undefined);
  log.append(await read(cloud, 2));
  cloud.fault = () => undefined;
  cloud.rows("queues.list", ACCOUNT_A).shift();
  log.append(await read(cloud, 3));
  return { log, first, queue: find(first, "queue", "queue-a").ref, worker: find(first, "worker").ref };
}

test("each time is answered from what was known then", async () => {
  const { log, queue } = await story();
  const delay = (hours: number): unknown => {
    const state = log.stateAt(queue, at(hours));
    return state.status === "present" ? state.node.attrs["delivery_delay"] : state.status;
  };
  assert.deepEqual([-1, 0, 0.5, 1, 2, 2.9, 3, 9].map(delay), ["not_recorded", 0, 0, 5, "unknown", "unknown", "absent", "absent"]);
  const lost = log.stateAt(queue, at(2));
  assert.ok(lost.status === "unknown" && lost.lastSeen.version === 2 && lost.lastSeen.observedAt === at(1));
  assert.equal(log.stateAt(queue, at(-1)).basis, null, "the first later snapshot is never used for an earlier time");
});

test("events give the interval of a change and never call a failed read a removal", async () => {
  const { log, queue } = await story();
  assert.deepEqual(log.eventsOf(queue, at(9)).map(({ event, after, by, fields }) => [event, after, by, fields.map((field) => field.field).join()]), [
    ["recorded", null, at(0), ""], ["changed", at(0), at(1), "delivery_delay"], ["lost", at(1), at(2), ""], ["removed", at(1), at(3), ""],
  ]);
  assert.deepEqual(log.eventsOf(queue, at(1)).map((item) => item.event), ["recorded", "changed"], "later events stay out of an earlier view");
  assert.deepEqual([log.revisionOf(queue, at(0)), log.revisionOf(queue, at(1)), log.revisionOf(queue, at(2))], [1, 2, null]);
});

test("a change that happened while the read failed is found when it works again", async () => {
  const log = history();
  const cloud = demoCloud();
  const first = await read(cloud, 0);
  log.append(first);
  const { ref } = find(first, "d1_database");
  cloud.fault = ({ operation }) => (operation === "d1.list" ? fail("unavailable") : undefined);
  log.append(await read(cloud, 1));
  log.append(await read(cloud, 2));
  cloud.fault = () => undefined;
  cloud.rows("d1.list", ACCOUNT_A)[0]!["jurisdiction"] = "us";
  log.append(await read(cloud, 3));
  assert.deepEqual(log.eventsOf(ref, at(3)).map((item) => [item.version, item.event, item.after, item.fields.map((field) => `${field.before}>${field.after}`).join()]), [
    [1, "recorded", null, ""], [2, "lost", at(0), ""], [4, "seen_again", at(0), "eu>us"],
  ]);
  const links = log.dependencyEventsOf(ref, at(3)).filter((item) => item.kind === "targets");
  assert.deepEqual(links.map((item) => [item.version, item.event]), [[1, "recorded"], [2, "lost"], [4, "seen_again"]]);
});

test("a field that one scan could not read is compared with the last one that did", async () => {
  const scope = scopeA({ approvals: fullApprovals });
  const log = history();
  const cloud = demoCloud();
  const first = await read(cloud, 0, scope);
  log.append(first);
  const { ref } = find(first, "d1_database");
  cloud.fault = ({ operation }) => (operation === "d1.schema" ? fail("timeout") : undefined);
  log.append(await read(cloud, 1, scope));
  cloud.fault = () => undefined;
  cloud.item("d1.schema", ACCOUNT_A, [{ success: true, results: [{ type: "table", name: "orders", tbl_name: "orders", sql: "CREATE TABLE orders (id TEXT)" }] }], "d1-a");
  log.append(await read(cloud, 2, scope));
  const changes = log.eventsOf(ref, at(2));
  assert.deepEqual(changes.map((item) => [item.version, item.event, item.after]), [[1, "recorded", null], [3, "changed", at(0)]]);
  assert.ok(changes[1]!.fields.some((field) => field.field === "schema_digest"));
});

test("a value that goes back while other fields are unread is still a change", async () => {
  const scope = scopeA({ approvals: fullApprovals });
  const log = history();
  const cloud = demoCloud();
  const first = await read(cloud, 0, scope);
  log.append(first);
  const { ref } = find(first, "d1_database");
  cloud.fault = ({ operation }) => (operation === "d1.schema" ? fail("timeout") : undefined);
  for (const [hours, value] of [[1, "us"], [2, "fedramp"], [3, "eu"]] as const) {
    cloud.rows("d1.list", ACCOUNT_A)[0]!["jurisdiction"] = value;
    log.append(await read(cloud, hours, scope));
  }
  assert.deepEqual(log.eventsOf(ref, at(3)).flatMap((item) => item.fields.map((field) => `${field.before}>${field.after}`)), ["eu>us", "us>fedramp", "fedramp>eu"]);
  assert.equal(log.revisionOf(ref, at(3)), 4);
  cloud.fault = ({ operation }) => (operation === "d1.list" ? fail("timeout") : undefined);
  log.append(await read(cloud, 4, scope));
  cloud.fault = () => undefined;
  log.append(await read(cloud, 5, scope));
  assert.deepEqual(log.eventsOf(ref, at(5)).slice(-2).map((item) => [item.event, item.fields.length]), [["lost", 0], ["seen_again", 0]]);
});

test("what was gone is unknown again when a later read fails", async () => {
  const { log, queue } = await story();
  const cloud = demoCloud();
  cloud.fault = ({ operation }) => (operation === "queues.list" ? fail("timeout") : undefined);
  log.append(await read(cloud, 4));
  const later = log.stateAt(queue, at(4));
  assert.ok(later.status === "unknown" && later.lastSeen.version === 2);
  assert.equal(log.stateAt(queue, at(3)).status, "absent");
  const old = log.stateAt(queue, at(3.5));
  assert.ok(old.status === "absent" && old.observedAt === at(3) && !old.expired);
});

test("the parts of a removed Worker stay absent as long as it does", async () => {
  const log = history();
  const cloud = demoCloud();
  const first = await read(cloud, 0);
  log.append(first);
  const { ref } = find(first, "version", "v2");
  cloud.rows("workers.list", ACCOUNT_A).shift();
  for (const hours of [1, 2]) log.append(await read(cloud, hours));
  assert.deepEqual([log.stateAt(ref, at(1)).status, log.stateAt(ref, at(2)).status], ["absent", "absent"]);
  cloud.fault = ({ operation }) => (operation === "workers.list" ? fail("timeout") : undefined);
  log.append(await read(cloud, 3));
  assert.equal(log.stateAt(ref, at(3)).status, "unknown");
});

test("a revocation covers the parts of a resource, whose names describe it", async () => {
  const { log, worker, first } = await story();
  const before = log.searchAt("", at(0), { limit: 1000 }).matches.length;
  log.revoke({ ref: worker }, at(5));
  const shown = log.searchAt("", at(0), { limit: 1000 }).matches;
  assert.ok(shown.length < before - 10);
  assert.ok(!shown.some((item) => item.label.startsWith("worker-a") || ["binding", "version", "build"].includes(item.kind)), JSON.stringify(shown));
  const inward = log.dependenciesAt(find(first, "d1_database").ref, at(0), "in")!;
  assert.ok(inward.withheld && !inward.complete && inward.resources.every((item) => item.resource.kind !== "binding"));
});

test("a caller cannot edit what the history returns", async () => {
  const { log, queue } = await story();
  const state = log.stateAt(queue, at(1));
  assert.throws(() => { (state as unknown as { node: { attrs: Record<string, unknown> } }).node.attrs["delivery_delay"] = 7; }, TypeError);
  assert.throws(() => { (log.eventsOf(queue, at(1))[0] as { event: string }).event = "removed"; }, TypeError);
  (log.versions as unknown[]).length = 0;
  assert.equal(log.versions.length, 4);
});

/** Random changes and failing reads. A second scan without failures says what really existed. */
test("random histories never call something gone that exists", async () => {
  const operations = ["d1.list", "d1.schema", "queues.list", "queues.consumers", "workers.list", "workers.settings", "workers.versions", "workers.deployments", "kv.list", "workflows.list", "durable_objects.list"];
  const scope = scopeA({ approvals: fullApprovals });
  let absent = 0;
  for (let seed = 1; seed <= 40; seed += 1) {
    const random = seeded(seed);
    const [cloud, log] = [demoCloud(), history()];
    const lists = ([["queues.list", ""], ["d1.list", ""], ["kv.list", ""], ["workers.list", ""], ["workers.versions", "worker-a"], ["workers.settings", "worker-a"]] as const).map(([id, parent]) => {
      const rows = cloud.rows(id, ACCOUNT_A, parent);
      return { rows, all: [...rows] };
    });
    const snapshots: Snapshot[] = [];
    const truth: Set<string>[] = [];
    for (let hour = 0; hour < 7; hour += 1) {
      for (let count = 0; hour > 0 && count < 3; count += 1) {
        const { rows, all } = lists[Math.floor(random() * lists.length)]!;
        const item = all[Math.floor(random() * all.length)]!;
        if (rows.includes(item)) rows.splice(rows.indexOf(item), 1);
        else rows.push(item);
      }
      for (const row of cloud.rows("d1.list", ACCOUNT_A)) row["jurisdiction"] = random() < 0.5 ? "eu" : "us";
      cloud.fault = () => undefined;
      truth.push(new Set((await read(cloud, hour, scope)).nodes.map((node) => node.ref)));
      const failing = new Set(operations.filter(() => random() < 0.2));
      cloud.fault = ({ operation }) => (failing.has(operation) ? fail("timeout") : undefined);
      snapshots.push(await read(cloud, hour, scope));
      log.append(snapshots.at(-1)!);
    }
    for (const ref of new Set(snapshots.flatMap((snapshot) => snapshot.nodes.map((node) => node.ref)))) {
      snapshots.forEach((snapshot, hour) => {
        const { status } = log.stateAt(ref, at(hour));
        const node = snapshot.nodes.find((item) => item.ref === ref);
        assert.equal(status === "present", node !== undefined, `seed ${seed}, hour ${hour}`);
        if (status !== "absent") return;
        absent += 1;
        assert.ok(!truth[hour]!.has(ref), `seed ${seed}, hour ${hour}: called absent and exists`);
      });
    }
  }
  assert.ok(absent > 100, "the test saw removals");
});

test("old evidence is marked as expired and still says when it was read", async () => {
  const { log, worker } = await story();
  const fresh = log.stateAt(worker, at(26));
  const old = log.stateAt(worker, at(28));
  assert.ok(fresh.status === "present" && !fresh.expired && old.status === "present" && old.expired && old.observedAt === at(3));
  const answer = log.dependenciesAt(worker, at(28), "in")!;
  assert.deepEqual([answer.expired, answer.complete], [true, false]);
});

test("dependencies follow the graph of the time asked about", async () => {
  const { log, worker } = await story();
  const queues = (hours: number): readonly string[] | undefined => log.dependenciesAt(worker, at(hours), "out")?.resources.filter((item) => item.resource.kind === "queue").map((item) => item.resource.label);
  assert.deepEqual([queues(0), queues(2), queues(3)], [["queue-a"], [], []]);
  assert.equal(log.dependenciesAt(worker, at(2), "out")!.complete, false, "a link to a queue that could not be read stays open");
  assert.ok(log.dependenciesAt(worker, at(2), "out")!.missingEvidence.some((item) => item.kind === "queue" && item.reason === "unknown"));
  assert.equal(log.dependenciesAt("ref_" + "0".repeat(40), at(0), "out"), null);
  assert.equal(log.driftBetween(at(0), at(1))?.changed.length, 1);
  assert.equal(log.driftBetween(at(-1), at(1)), null);
  assert.throws(() => log.driftBetween(at(1), at(0)), { code: "invalid" });
});

test("a revocation hides every time at once, and only a newer decision lifts it", async () => {
  const { log, first, queue, worker } = await story();
  assert.equal(log.searchAt("queue-a", at(0), { kinds: ["queue"] }).matches.length, 2);
  log.revoke({ ref: queue }, at(5));
  assert.equal(log.stateAt(queue, at(0)).status, "not_recorded", "the answer is the one for a resource that never existed");
  assert.deepEqual(log.searchAt("queue-a", at(0), { kinds: ["queue"] }).matches.map((item) => item.label), ["queue-a-dlq"]);
  assert.deepEqual([log.eventsOf(queue, at(9)), log.dependencyEventsOf(queue, at(9))], [[], []]);
  const linked = (ref: string): boolean => first.edges.some((edge) => edge.to === queue && log.dependencyEventsOf(edge.from, at(9)).some((item) => item.to === ref));
  assert.ok(first.edges.some((edge) => edge.to === queue) && !linked(queue), "its neighbours do not name it either");
  const seen = log.dependenciesAt(worker, at(0), "out")!;
  assert.ok(seen.withheld && !seen.complete && !JSON.stringify(seen).includes(queue));
  const drift = log.driftBetween(at(0), at(3))!;
  assert.ok(!JSON.stringify(drift).includes(queue) && !drift.conclusive);
  const unrelated = log.driftBetween(at(0), at(1))!;
  assert.deepEqual([unrelated.unchanged, unrelated.conclusive], [0, false], "no count that would tell how much is hidden");
  log.restore({ ref: queue }, at(5));
  assert.equal(log.stateAt(queue, at(0)).status, "not_recorded", "at the same time the revocation wins");
  log.restore({ ref: queue }, at(4));
  assert.equal(log.stateAt(queue, at(0)).status, "not_recorded", "an older decision that arrives late changes nothing");
  log.restore({ ref: queue }, at(6));
  assert.equal(log.stateAt(queue, at(0)).status, "present");
  log.revoke({ account: "acct-a" }, at(7));
  assert.deepEqual([log.stateAt(worker, at(0)).status, log.searchAt("", at(0)).matches.length], ["not_recorded", 0]);
});

test("a comparison that hides something is never called conclusive", async () => {
  const cloud = demoCloud();
  const [log, scope] = [history(), scopeA({ approvals: fullApprovals })];
  const at0 = (await scan({ cloud, scope, adapters: [storageAdapter()] })).snapshot;
  log.append(at0);
  log.append((await scan({ cloud, scope, adapters: [storageAdapter()], clock: fixedClock(EPOCH + HOUR) })).snapshot);
  assert.equal(log.driftBetween(at(0), at(1))!.conclusive, true);
  log.revoke({ ref: find(at0, "d1_database").ref }, at(1));
  assert.equal(log.driftBetween(at(0), at(1))!.conclusive, false);
});

test("a version that is older, damaged or foreign is refused", async () => {
  const log = history();
  const first = await read(demoCloud(), 1);
  log.append(first);
  assert.throws(() => log.append(first), { code: "stale" });
  assert.throws(() => log.append({ ...first, createdAt: at(2) }), { code: "conflict" });
  const foreign = await read(demoCloud(), 2, scopeA({ project: "demo-other" }));
  assert.throws(() => log.append(foreign), { code: "conflict" });
  assert.throws(() => log.stateAt("ref_x", "yesterday"), { code: "invalid" });
  assert.throws(() => log.stateAt("ref_x", "2026-01-01T00:00:00"), { code: "invalid" }, "a time without a zone depends on the host");
  assert.equal(log.versions.length, 1);
  const store = new MemoryStore();
  const other = history({ store: { put: () => {}, get: (digest) => store.get(digest) } });
  other.append(first);
  assert.throws(() => other.stateAt(find(first, "worker").ref, at(1)), { code: "unavailable" });
});

test("the chain digest covers every version before it", async () => {
  const [a, b] = [history(), history()];
  a.append(await read(demoCloud(), 0));
  b.append(await read(demoCloud(), 0.5));
  const last = await read(demoCloud(), 1);
  assert.notEqual(a.append(last).chain, b.append(last).chain);
});

test("ownership answers with what was known, and corrections do not rewrite it", () => {
  const owners = new Ownership();
  const entry = (owner: string, validFrom: number, recordedAt: number) => ({ resource: "db-a", owner, validFrom: at(validFrom), recordedAt: at(recordedAt), basis: "register" });
  owners.record(entry("team-one", 0, 0));
  owners.record(entry("team-two", 5, 6));
  owners.record(entry("team-three", 5, 8));
  const owner = (time: number, known?: number): string | undefined => owners.ownerAt("db-a", at(time), known === undefined ? undefined : at(known))?.owner;
  assert.deepEqual([owner(-1), owner(1), owner(5), owner(5, 7), owner(5, 9), owner(9)], [undefined, "team-one", "team-one", "team-two", "team-three", "team-three"]);
  assert.equal(owners.changesOf("db-a", at(6)).length, 2);
  assert.equal(owners.ownerAt("db-b", at(9)), null, "nobody on record is not the project by default");
  assert.throws(() => owners.record(entry("late", 0, 7)), { code: "stale" });
  assert.throws(() => owners.record({ ...entry("x", 0, 9), basis: " " }), { code: "invalid" });
});

// Incremental scans ---------------------------------------------------------------------------------------------------

const TWO: Scope = scopeA({
  accounts: [...scopeA().accounts, { alias: "acct-b", id: ACCOUNT_B, env: "dev", isolation: "dedicated", zones: [] }],
  approvals: { r2Prefixes: { "acct-a/bucket-a": ["reports/"], "bucket-a": ["private/"] } },
});
const ADAPTERS: readonly Adapter[] = [workersAdapter(), storageAdapter()];
const options = (cloud: FakeCloud, hours: number, scope = TWO) => ({ scope, provider: cloud, policy: allowAll, clock: fixedClock(EPOCH + hours * HOUR), integration: "mock" as const });

test("an increment equals a full scan and keeps the age of what it did not read", async () => {
  const cloud = demoCloud();
  const base = (await scan({ cloud, scope: TWO, adapters: ADAPTERS })).snapshot;
  cloud.rows("workers.list", ACCOUNT_B).push({ id: "worker-new", tag: "tag-new" });
  cloud.calls.length = 0;
  const { snapshot } = await runIncrement({ ...options(cloud, 2), base, accounts: ["acct-b"] }, ADAPTERS);
  assert.ok(cloud.calls.length > 0 && cloud.calls.every((call) => call.path["account_id"] === ACCOUNT_B));
  const full = (await scan({ cloud, scope: TWO, adapters: ADAPTERS, clock: fixedClock(EPOCH + 2 * HOUR) })).snapshot;
  assert.equal(snapshot.contentDigest, full.contentDigest);
  assert.deepEqual(compareSnapshots(base, snapshot).added.map((node) => node.label), ["worker-new"]);
  const log = history({ maxAgeMs: HOUR });
  log.append(base);
  log.append(snapshot);
  const age = (label: string, account: string): unknown => { const state = log.stateAt(snapshot.nodes.find((node) => node.label === label && node.account === account)!.ref, at(2)); return state.status === "present" && state.expired; };
  assert.deepEqual([age("worker-a", "acct-a"), age("worker-new", "acct-b")], [true, false]);
});

test("two increments from one base cannot undo each other", async () => {
  const cloud = demoCloud();
  const base = (await scan({ cloud, scope: TWO, adapters: ADAPTERS })).snapshot;
  cloud.rows("d1.list", ACCOUNT_A).push({ uuid: "d1-new", name: "db-new" });
  const [one, two] = [await runIncrement({ ...options(cloud, 1), base, accounts: ["acct-a"] }, ADAPTERS), await runIncrement({ ...options(cloud, 2), base, accounts: ["acct-b"] }, ADAPTERS)];
  const log = history();
  log.append(base);
  log.append(one.snapshot);
  assert.throws(() => log.append(two.snapshot), { code: "stale" }, "it still holds the first account as it was before");
  assert.throws(() => mergeScans({ ...base, nodes: [] }, two.snapshot, TWO), { code: "conflict" }, "an edited base gets no new seal");
});

test("an increment under other grants, policy or time is refused", async () => {
  const cloud = demoCloud();
  const base = (await scan({ cloud, scope: TWO, adapters: ADAPTERS, clock: fixedClock(EPOCH + HOUR) })).snapshot;
  const attempt = (scope: Scope, hours = 2, accounts = ["acct-b"]) => runIncrement({ ...options(cloud, hours, scope), base, accounts }, ADAPTERS);
  cloud.calls.length = 0;
  await assert.rejects(attempt({ ...TWO, approvals: {} }), { code: "conflict" }, "a withdrawn approval ends the use of what it showed");
  await assert.rejects(attempt({ ...TWO, policyRevision: "policy-2" }), { code: "conflict" });
  await assert.rejects(attempt({ ...TWO, revoked: true }), { code: "denied" });
  await assert.rejects(attempt(TWO, 2, ["acct-z"]), { code: "invalid" });
  assert.equal(cloud.calls.length, 0, "refused before any read");
  await assert.rejects(attempt(TWO, 0), { code: "stale" });
  const part = (await scan({ cloud, scope: { ...TWO, accounts: [TWO.accounts[1]!] }, adapters: ADAPTERS, clock: fixedClock(EPOCH + 2 * HOUR) })).snapshot;
  assert.throws(() => mergeScans(base, part, TWO), { code: "conflict" }, "the part was read with an approval that narrowing removes");
});

test("an edited base causes no reads and a sealed foreign or intended scan cannot replace an account", async () => {
  const cloud = demoCloud();
  const base = (await scan({ cloud, scope: TWO, adapters: ADAPTERS })).snapshot;
  cloud.calls.length = 0;
  await assert.rejects(runIncrement({ ...options(cloud, 2), base: { ...base, nodes: [] }, accounts: ["acct-b"] }, ADAPTERS), { code: "conflict" });
  assert.equal(cloud.calls.length, 0);
  const part = (await scan({ cloud, scope: narrowScope(TWO, ["acct-b"]), adapters: ADAPTERS, clock: fixedClock(EPOCH + 2 * HOUR) })).snapshot;
  assert.doesNotThrow(() => mergeScans(base, part, TWO));
  const { digest: _digest, contentDigest: _content, schema: _schema, ...body } = part;
  const foreign = find(base, "d1_database");
  const cell = base.cells.find(({ id }) => id === foreign.cell)!;
  for (const other of [
    sealSnapshot({ ...body, project: "foreign" }),
    sealSnapshot({ ...body, plane: "intended" }),
    sealSnapshot({ ...body, nodes: [...body.nodes, foreign], cells: [...body.cells, cell] }),
  ]) {
    assert.throws(() => mergeScans(base, other, TWO), { code: "conflict" });
  }
});

test("narrowing never widens an approval that names no account", () => {
  assert.deepEqual(narrowScope(TWO, ["acct-a"]).approvals?.r2Prefixes, { "acct-a/bucket-a": ["reports/"] });
  assert.deepEqual(narrowScope(TWO, ["acct-b"]).approvals?.r2Prefixes, {});
  assert.deepEqual(narrowScope({ ...TWO, approvals: { workerSource: ["worker-a", "acct-b/worker-a"] } }, ["acct-b"]).approvals?.workerSource, ["acct-b/worker-a"]);
});
