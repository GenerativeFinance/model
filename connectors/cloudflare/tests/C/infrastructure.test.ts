/** The estate as a graph over time: one resource with all around it, evidence for a plan, and what erasure really does. integration: mock */
import assert from "node:assert/strict";
import { copyFileSync, existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { gunzipSync } from "node:zlib";
import { HistoryArchive } from "../../inventory/archive.ts";
import { sha256 } from "../../inventory/canonical.ts";
import { InventoryError } from "../../inventory/errors.ts";
import { evidenceRecord, parseEvidence, recheckEvidence, RESOURCE_EVIDENCE } from "../../inventory/evidence.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { History, MemoryStore } from "../../inventory/history.ts";
import { runIncrement } from "../../inventory/increment.ts";
import { contextRecords } from "../../inventory/context.ts";
import { imbalances } from "../../inventory/infrastructure.ts";
import type { Snapshot } from "../../inventory/snapshot.ts";
import { ACCOUNT_A, ACCOUNT_B, adaptersWith, allowAll, CANARY, COMMIT, demoCloud, EPOCH, fail, fixedClock, scan, scopeA, type Json } from "./cloud.ts";

const HOUR = 3_600_000;
const OPTIONS = { maxAgeMs: 24 * HOUR };
const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
const refused = (code: string) => (error: unknown): boolean => error instanceof InventoryError && error.code === code;
const both = scopeA({ accounts: [scopeA().accounts[0]!, { alias: "acct-b", id: ACCOUNT_B, env: "prod", isolation: "dedicated", zones: [] }] });
const find = (snapshot: Snapshot, kind: string, label: string) => snapshot.nodes.find((node) => node.account === "acct-a" && node.kind === kind && node.label === label)!;
type Step = (cloud: ReturnType<typeof demoCloud>) => void;

/** One scan each hour. A step changes the simulated account before its scan. */
async function story(...steps: readonly Step[]): Promise<readonly Snapshot[]> {
  const cloud = demoCloud();
  const out = [(await scan({ cloud, scope: both, clock: fixedClock() })).snapshot];
  for (const [index, step] of steps.entries()) {
    step(cloud);
    out.push((await runIncrement({ scope: both, provider: cloud, policy: allowAll, clock: fixedClock(EPOCH + (index + 1) * HOUR), integration: "mock", base: out.at(-1)!, accounts: ["acct-a"] }, adaptersWith())).snapshot);
  }
  return out;
}
const historyOf = (snapshots: readonly Snapshot[]): History => {
  const history = new History({ ...OPTIONS, store: new MemoryStore() });
  for (const snapshot of snapshots) history.append(snapshot);
  return history;
};
function place(t: TestContext): string {
  const dir = mkdtempSync(join(tmpdir(), "infrastructure-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}
const deployed = (cloud: ReturnType<typeof demoCloud>, id: string, split: Readonly<Record<string, number>>, when: string): void => {
  const rows = cloud.rows("workers.deployments", ACCOUNT_A, "worker-a");
  rows.unshift({ ...rows[0]!, id, created_on: when, versions: Object.entries(split).map(([version_id, percentage]) => ({ version_id, percentage })) });
};

test("a Worker is shown with its entrances, its data, what serves and what a change touches", async () => {
  const [snapshot] = await story();
  const history = historyOf([snapshot!]);
  const worker = find(snapshot!, "worker", "worker-a").ref;
  const picture = history.pictureAt(worker, at(0), { action: "delete" })!;
  assert.deepEqual([picture.resource.label, picture.basis.version, picture.expired], ["worker-a", 1, false]);
  assert.ok(picture.entrances.some((item) => item.by === "routes_to") && picture.entrances.some((item) => item.by === "hosts"), JSON.stringify(picture.entrances));
  const direct = picture.needs.filter((item) => item.state === "resolved").map((item) => item.target!.kind);
  assert.ok(direct.includes("d1_database"));
  assert.ok(picture.data.every((item) => item.through.length > 0), "each place names the bindings that lead to it");
  assert.ok(picture.serving!.active.length > 0);
  assert.ok(picture.impact.affected.some((item) => item.effect === "broken"));
  // No read exists for these, so silence about them is not "none".
  assert.ok(picture.open.monitoring!.some((item) => item.startsWith("tail consumers")));
  assert.deepEqual(picture.open.intent, ["not compared"]);
  assert.ok(!JSON.stringify(picture).includes(CANARY));
  assert.equal(history.pictureAt(worker, "2020-01-01T00:00:00Z"), null, "nothing was recorded then");
});

test("a failed read opens the parts that rest on it, and only those", async () => {
  const [, broken] = await story((cloud) => void (cloud.fault = ({ operation }) => (operation === "workers.routes" ? fail("timeout") : undefined)));
  const worker = find(broken!, "worker", "worker-a").ref;
  const picture = historyOf([broken!]).pictureAt(worker, at(1))!;
  assert.ok(picture.open.entrances!.some((item) => item.startsWith("route:")));
  assert.ok(picture.entrances.every((item) => item.by !== "routes_to"));
  assert.ok(!(picture.open.needs ?? []).some((item) => item.startsWith("route")));
  assert.ok(imbalances(new ResourceGraph(broken!)).every((item) => item.problem !== "no_entrance"), "an unread route could lead to it");
});

test("a revoked neighbour leaves a mark and no name", async () => {
  const [snapshot] = await story();
  const history = historyOf([snapshot!]);
  const worker = find(snapshot!, "worker", "worker-a").ref;
  const store = history.pictureAt(worker, at(0))!.needs.find((item) => item.target?.kind === "d1_database")!.target!;
  history.revoke({ ref: store.ref }, at(0));
  const picture = history.pictureAt(worker, at(0))!;
  assert.ok(picture.needs.some((item) => item.state === "withheld" && item.target === null));
  assert.ok(picture.open.data!.includes("withheld"));
  assert.ok(!JSON.stringify(picture).includes(store.ref) && !picture.data.some((item) => item.resource.label === store.label));
  assert.equal(history.pictureAt(store.ref, at(0)), null);
});

test("what served when: a rollback is told from a new version, and a failed read from both", async () => {
  const cloud = demoCloud();
  const [older, newer] = [...cloud.rows("workers.versions", ACCOUNT_A, "worker-a")].sort((a, b) => Number(a["number"]) - Number(b["number"])).map((item: Json) => String(item["id"])) as [string, string];
  const snapshots = await story(
    (it) => deployed(it, "dep-new", { [newer]: 100 }, at(1)),
    (it) => void (it.fault = ({ operation }) => (operation === "workers.deployments" ? fail("timeout") : undefined)),
    (it) => void (it.fault = () => undefined),
    (it) => deployed(it, "dep-back", { [older]: 100 }, at(4)),
  );
  const history = historyOf(snapshots);
  const worker = find(snapshots[0]!, "worker", "worker-a").ref;
  const changes = history.servingChanges(worker, at(9));
  assert.deepEqual(changes.map((item) => item.change), ["recorded", "moved", "not_known", "known_again", "went_back"]);
  assert.deepEqual([changes.at(-1)!.after, changes.at(-1)!.by], [at(3), at(4)], "the time in which it lies, not a moment");
  assert.equal(changes[2]!.active.length, 0);
  assert.deepEqual(history.servingChanges(worker, at(1)).map((item) => item.change), ["recorded", "moved"], "later knowledge stays out");
  history.revoke({ ref: worker }, at(9));
  assert.deepEqual(history.servingChanges(worker, at(9)), []);
});

test("an evidence record names its reading, and is checked again before use", async () => {
  const snapshots = await story(
    () => {},
    (cloud) => void (cloud.rows("queues.list", ACCOUNT_A)[0]!["settings"] = { delivery_delay: 5 }),
    (cloud) => void (cloud.fault = ({ operation }) => (operation === "queues.list" ? fail("timeout") : undefined)),
  );
  const history = historyOf(snapshots);
  const node = find(snapshots[0]!, "queue", "queue-a");
  const subject = { handle: `ref_${"1".repeat(40)}`, kind: "queue", env: "prod", ref: node.ref };
  const record = evidenceRecord(history, subject, at(0));
  assert.deepEqual([record.contract, record.state, record.integration, record.basis!.version, record.revision, record.valid_until, record.reasons], [RESOURCE_EVIDENCE, "present", "mock", 1, 1, at(24), []]);
  assert.ok(!JSON.stringify(record).includes(node.ref), "the inventory ref stays with the host");
  assert.deepEqual(recheckEvidence(history, record, subject, at(1)).changes, [], "a newer reading of the same thing is no change");
  assert.equal(recheckEvidence(history, record, subject, at(1)).holds, true);
  assert.deepEqual(recheckEvidence(history, record, subject, at(2)).changes, ["configuration_changed"]);
  assert.deepEqual(recheckEvidence(history, record, subject, at(3)).changes, ["state_unknown"], "a failed read is neither the old state nor absence");
  assert.throws(() => parseEvidence({ ...record, revision: 7 }), refused("conflict"));
  assert.throws(() => recheckEvidence(history, record, { ...subject, handle: `ref_${"2".repeat(40)}` }, at(1)), refused("conflict"));
  assert.throws(() => evidenceRecord(history, { ...subject, handle: node.ref }, at(0)), refused("invalid"));

  const worker = { handle: `ref_${"3".repeat(40)}`, kind: "worker", env: "prod", ref: find(snapshots[0]!, "worker", "worker-a").ref };
  const serves = evidenceRecord(history, worker, at(0));
  assert.deepEqual(serves.serving!.versions.map((item) => item.percentage), [90, 10]);
  assert.ok(serves.serving!.versions.some((item) => item.commit === COMMIT) && typeof serves.serving!.newest === "number");
  assert.deepEqual(evidenceRecord(history, worker, at(60)).reasons, ["expired"]);
  assert.deepEqual(evidenceRecord(historyOf([]), worker, at(0)).reasons, ["not_recorded"]);
});

test("a changed split and an older copy of the history both end a record", async () => {
  const cloud = demoCloud();
  const [first] = cloud.rows("workers.versions", ACCOUNT_A, "worker-a").map((item) => String(item["id"]));
  const snapshots = await story((it) => deployed(it, "dep-new", { [first!]: 100 }, at(1)));
  const subject = { handle: `ref_${"3".repeat(40)}`, kind: "worker", env: "prod", ref: find(snapshots[0]!, "worker", "worker-a").ref };
  const history = historyOf(snapshots);
  assert.deepEqual(recheckEvidence(history, evidenceRecord(history, subject, at(0)), subject, at(1)).changes, ["serving_changed"]);
  const other = historyOf(await story(() => {}));
  assert.ok(recheckEvidence(historyOf(snapshots.slice(0, 1)), evidenceRecord(history, subject, at(1)), subject, at(1)).changes.includes("other_history"));
  assert.equal(other.versions.length, 2);
});

test("context for a specialist names only what the caller was given", async () => {
  const [snapshot] = await story();
  const history = historyOf([snapshot!]);
  const [worker, store] = [find(snapshot!, "worker", "worker-a"), find(snapshot!, "d1_database", "db-a")];
  const subjects = [{ handle: `ref_${"1".repeat(40)}`, kind: "worker", env: "prod", ref: worker.ref }, { handle: `ref_${"2".repeat(40)}`, kind: "d1_database", env: "prod", ref: store.ref }, { handle: `ref_${"3".repeat(40)}`, kind: "queue", env: "prod", ref: `ref_${"4".repeat(40)}` }];
  const { records, missing } = contextRecords(history, subjects, at(1));
  assert.equal(records.length, 2);
  assert.deepEqual(missing, [{ resource: subjects[2]!.handle, reasons: ["not_recorded"] }]);
  assert.ok(records.every((item) => item.integration === "mock" && sha256(item.text) === item.sha256));
  // The fields of `Outside` in `src/gefi_model/retrieval/context.py`, which refuses any other.
  assert.deepEqual(Object.keys(records[0]!).sort(), ["as_of", "data_class", "integration", "locator", "project", "role", "sha256", "source_id", "text", "valid_until"]);
  assert.ok(records.every((item) => item.project === snapshot!.project));
  assert.deepEqual(contextRecords(historyOf([]), subjects.slice(0, 1), at(1)), { contract: "gefi.cloudflare.context-records.draft3", records: [], missing: [{ resource: subjects[0]!.handle, reasons: ["not_recorded"] }] });
  const all = JSON.stringify(records);
  for (const node of snapshot!.nodes) assert.ok(!all.includes(node.ref));
  assert.ok(records[0]!.text.includes('"label":"db-a"') && records[0]!.text.includes('"not_assigned":true') && !all.includes("queue-a") && !all.includes(CANARY));
});

/** Everything in the file, unpacked, as a person with the file could read it. */
function contentOf(path: string): string {
  // The open archive holds a lock, so a copy is read.
  const copy = `${path}.${Math.random()}`;
  copyFileSync(path, copy);
  const db = new DatabaseSync(copy, { readOnly: true });
  try {
    return [
      ...db.prepare("SELECT data FROM parts").all().map((row) => gunzipSync(row["data"] as Uint8Array).toString("utf8")),
      ...db.prepare("SELECT manifest FROM snapshots").all().map((row) => String(row["manifest"])),
      ...db.prepare("SELECT entry FROM journal").all().map((row) => String(row["entry"])),
    ].join("\n");
  } finally {
    db.close();
  }
}

test("hiding leaves the data in the file, and erasing makes a file that never had it", async (t) => {
  const dir = place(t);
  const [old, fresh] = [join(dir, "old.sqlite"), join(dir, "new.sqlite")];
  const snapshots = await story((cloud) => void (cloud.rows("queues.list", ACCOUNT_A)[0]!["settings"] = { delivery_delay: 5 }));
  const archive = new HistoryArchive(old, OPTIONS);
  t.after(() => archive.close());
  for (const snapshot of snapshots) archive.append(snapshot);
  const [worker, queue] = [find(snapshots[0]!, "worker", "worker-a"), find(snapshots[0]!, "queue", "queue-a")];
  const subject = { ref: worker.ref };
  const parts = archive.history.coveredBy(subject);
  assert.ok(parts.size > 3, "its bindings, versions and deployments go with it");
  archive.assign({ resource: worker.ref, owner: "team-a", validFrom: at(0), recordedAt: at(1), basis: "register 1" });
  archive.assign({ resource: "worker-key", owner: "team-a", validFrom: at(0), recordedAt: at(1), basis: "register 2" });
  archive.assign({ resource: queue.ref, owner: "team-b", validFrom: at(0), recordedAt: at(1), basis: "register 3" });
  assert.deepEqual(archive.dispositionOf(subject), { state: "shown", stored: parts.size, receipt: null });
  assert.throws(() => archive.eraseInto(fresh, subject, { at: at(1), basis: "ticket 7" }), refused("conflict"), "first it must be hidden");

  const before = archive.history.eventsOf(queue.ref, at(1));
  archive.revoke(subject, at(1));
  assert.equal(archive.dispositionOf(subject).state, "hidden");
  assert.equal(archive.history.stateAt(worker.ref, at(1)).status, "not_recorded");
  assert.ok(contentOf(old).includes(worker.ref), "a revoked resource is still in the file");

  const { receipt, head } = archive.eraseInto(fresh, subject, { at: at(1), basis: "ticket 7", owners: ["worker-key"] });
  assert.deepEqual([receipt.versions, receipt.resources, receipt.from], [2, parts.size, archive.head]);
  assert.ok(receipt.references > 0, "a route pointed at it");
  assert.ok(receipt.not_erased.includes("the file it was made from") && contentOf(old).includes(worker.ref));
  const left = contentOf(fresh);
  for (const ref of parts) if (ref !== worker.ref) assert.ok(!left.includes(ref));
  // The decision itself names the ref. Without it the next scan would show the resource again.
  assert.equal(left.split("\n").filter((line) => line.includes(worker.ref)).every((line) => /"type":"(?:revoke|erased)"/u.test(line)), true);
  assert.ok(!left.includes("worker-key"));

  const next = new HistoryArchive(fresh, { ...OPTIONS, expectedHead: head });
  t.after(() => next.close());
  assert.equal(next.dispositionOf(subject).state, "erased");
  assert.equal(next.dispositionOf({ ref: `ref_${"9".repeat(40)}` }).state, "not_recorded");
  assert.deepEqual(next.history.eventsOf(queue.ref, at(1)), before, "nothing changes for the others");
  assert.equal(next.ownership.ownerAt(queue.ref, at(1))!.owner, "team-b");
  assert.equal(next.ownership.ownerAt(worker.ref, at(1)), null);
  next.restore(subject, at(2));
  assert.equal(next.history.stateAt(worker.ref, at(1)).status, "not_recorded", "a later decision cannot bring it back");
});

test("after an erasure a scan that still sees the resource does not show it, and calls it neither new nor gone", async (t) => {
  const dir = place(t);
  const snapshots = await story(() => {}, () => {});
  const archive = new HistoryArchive(join(dir, "old.sqlite"), OPTIONS);
  t.after(() => archive.close());
  for (const snapshot of snapshots.slice(0, 2)) archive.append(snapshot);
  const queue = find(snapshots[0]!, "queue", "queue-a").ref;
  archive.revoke({ ref: queue }, at(1));
  archive.eraseInto(join(dir, "new.sqlite"), { ref: queue }, { at: at(1), basis: "ticket 8" });
  const next = new HistoryArchive(join(dir, "new.sqlite"), OPTIONS);
  t.after(() => next.close());
  next.append(snapshots[2]!);
  assert.equal(next.history.stateAt(queue, at(2)).status, "not_recorded");
  assert.deepEqual(next.history.eventsOf(queue, at(2)), []);
  const drift = next.history.driftBetween(at(1), at(2))!;
  assert.ok(!JSON.stringify(drift).includes(queue) && !drift.conclusive);
  // It is in the file again, because the host scanned it again. That is said, too.
  assert.equal(next.dispositionOf({ ref: queue }).state, "hidden");
});

test("a whole account can be erased, and a failed erasure leaves no file", async (t) => {
  const dir = place(t);
  const old = join(dir, "old.sqlite");
  const snapshots = await story(() => {});
  const archive = new HistoryArchive(old, OPTIONS);
  for (const snapshot of snapshots) archive.append(snapshot);
  const kept = find(snapshots[0]!, "worker", "worker-a").ref;
  archive.revoke({ account: "acct-b" }, at(1));
  const { receipt } = archive.eraseInto(join(dir, "new.sqlite"), { account: "acct-b" }, { at: at(1), basis: "ticket 9" });
  assert.ok(receipt.resources > 0);
  const next = new HistoryArchive(join(dir, "new.sqlite"), OPTIONS);
  t.after(() => next.close());
  assert.equal(next.history.stateAt(kept, at(1)).status, "present");
  assert.ok(contentOf(join(dir, "new.sqlite")).split("\n").every((line) => !line.includes("acct-b") || /"type":"(?:revoke|erased)"/u.test(line)));
  assert.throws(() => archive.eraseInto(join(dir, "new.sqlite"), { account: "acct-b" }, { at: at(1), basis: "ticket 9" }), refused("conflict"), "an existing file is never written over");

  archive.close();
  const damaged = join(dir, "damaged.sqlite");
  copyFileSync(old, damaged);
  const size = readFileSync(damaged).length;
  const holder = new HistoryArchive(damaged, OPTIONS);
  t.after(() => holder.close());
  assert.throws(() => holder.eraseInto(join(dir, "none", "x.sqlite"), { account: "acct-b" }, { at: at(1), basis: "ticket 9" }));
  assert.ok(!existsSync(join(dir, "none")) && readFileSync(damaged).length === size);
});
