import assert from "node:assert/strict";
import { copyFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { HistoryArchive } from "../../inventory/archive.ts";
import { History, MemoryStore } from "../../inventory/history.ts";
import { mergeScans, narrowScope, runIncrement } from "../../inventory/increment.ts";
import { sealSnapshot } from "../../inventory/snapshot.ts";
import { storageAdapter } from "../../storage/read/index.ts";
import { ACCOUNT_A, ACCOUNT_B, allowAll, demoCloud, EPOCH, fail, fixedClock, ok, scan, scopeA } from "./cloud.ts";

const adapters = [storageAdapter()];
const db = (id: string, name = id) => ({ uuid: id, name });
const listed = (response: Awaited<ReturnType<typeof scan>>) => response.snapshot.nodes.filter((node) => node.kind === "d1_database");
const coverage = (response: Awaited<ReturnType<typeof scan>>) => response.snapshot.cells.find((cell) => cell.operation === "d1.list")?.state;
const HOUR = 3600000;
const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
const two = scopeA({ accounts: [...scopeA().accounts, { alias: "acct-b", id: ACCOUNT_B, env: "dev", isolation: "dedicated", zones: [] }] });
const options = { maxAgeMs: 24 * HOUR };

test("overlapping pages advance on distinct rows and a stale page echo supplies no observations", async () => {
  const cloud = demoCloud();
  const pages = [[db("one"), db("two")], [db("two"), db("three")], [db("four")]];
  cloud.fault = ({ operation, query }) => {
    if (operation !== "d1.list") return undefined;
    const page = Number(query["page"]);
    return ok(pages[page - 1], { page, totalCount: 4 });
  };
  const clean = await scan({ cloud, adapters });
  assert.equal(coverage(clean), "complete");
  assert.deepEqual(listed(clean).map((node) => node.label).sort(), ["four", "one", "three", "two"]);
  cloud.fault = ({ operation, query }) => operation !== "d1.list" ? undefined : query["page"] === 1
    ? ok(pages[0], { page: 1, totalCount: 4 }) : ok([db("stale")], { page: 1, totalCount: 4 });
  const stale = await scan({ cloud, adapters });
  assert.equal(coverage(stale), "partial");
  assert.ok(stale.snapshot.gaps.some((gap) => gap.operation === "d1.list" && gap.code === "count_mismatch"));
  assert.deepEqual(listed(stale).map((node) => node.label).sort(), ["one", "two"]);
  cloud.calls.length = 0;
  cloud.fault = ({ operation, query }) => operation !== "d1.list" ? undefined : ok(
    Number(query["page"]) === 1 ? pages[0] : [...pages[0]!].reverse(), { totalCount: 4 });
  const loop = await scan({ cloud, adapters });
  assert.ok(loop.snapshot.gaps.some((gap) => gap.operation === "d1.list" && gap.code === "cursor_loop"));
  assert.equal(cloud.calls.filter((call) => call.operation === "d1.list").length, 2);
});

test("conflicting observations are withheld in either order and one large page respects the item cap", async () => {
  const cloud = demoCloud();
  const ambiguous = [db("same", "before"), db("same", "after"), db("stable")];
  cloud.list("d1.list", ACCOUNT_A, ambiguous);
  const first = await scan({ cloud, adapters });
  cloud.list("d1.list", ACCOUNT_A, [...ambiguous].reverse());
  const second = await scan({ cloud, adapters });
  assert.equal(first.snapshot.digest, second.snapshot.digest);
  assert.equal(coverage(first), "partial");
  assert.deepEqual(listed(first).map((node) => node.label), ["stable"]);
  assert.ok(first.snapshot.gaps.some((gap) => gap.operation === "d1.list" && gap.code === "conflict"));
  cloud.list("d1.list", ACCOUNT_A, [db("one"), db("two"), db("three")]);
  const capped = await scan({ cloud, adapters, limits: { maxItems: 2 } });
  assert.equal(coverage(capped), "partial");
  assert.equal(listed(capped).length, 2);
});

test("an interrupted increment leaves missing resources unknown until a complete retry proves removal", async () => {
  const cloud = demoCloud().list("d1.list", ACCOUNT_A, [db("one"), db("two")]).list("d1.list", ACCOUNT_B, [db("one")]);
  cloud.pageSize = 1;
  const base = (await scan({ cloud, scope: two, adapters })).snapshot;
  const removed = base.nodes.find((node) => node.kind === "d1_database" && node.account === "acct-a" && node.label === "two")!;
  const retained = base.nodes.find((node) => node.kind === "d1_database" && node.account === "acct-b")!;
  const run = (snapshot: typeof base, hours: number) => runIncrement({ scope: two, base: snapshot, accounts: ["acct-a"], provider: cloud,
    integration: "mock", policy: allowAll, clock: fixedClock(EPOCH + hours * HOUR) }, adapters);
  cloud.fault = ({ operation, query }) => operation === "d1.list" && query["page"] === 2 ? fail("timeout") : undefined;
  const partial = await run(base, 1);
  const history = new History({ ...options, store: new MemoryStore() });
  history.append(base);
  history.append(partial.snapshot);
  assert.equal(history.stateAt(removed.ref, at(1)).status, "unknown");
  assert.equal(history.stateAt(retained.ref, at(1)).status, "present");
  assert.ok(partial.snapshot.gaps.some((gap) => gap.operation === "d1.list" && gap.code === "timeout"));
  assert.deepEqual(partial.snapshot.cells.filter((cell) => cell.account === "acct-b"), base.cells.filter((cell) => cell.account === "acct-b"));
  cloud.fault = () => undefined;
  cloud.list("d1.list", ACCOUNT_A, [db("one")]);
  const recovered = await run(partial.snapshot, 2);
  history.append(recovered.snapshot);
  assert.equal(history.stateAt(removed.ref, at(2)).status, "absent");
  assert.equal(history.stateAt(removed.ref, at(1)).status, "unknown");
  const full = await scan({ cloud, scope: two, clock: fixedClock(EPOCH + 2 * HOUR), adapters });
  assert.equal(recovered.snapshot.contentDigest, full.snapshot.contentDigest);

  const { snapshot } = await scan({ cloud, scope: narrowScope(two, ["acct-a"]), clock: fixedClock(EPOCH + 3 * HOUR), adapters });
  const { schema: _schema, digest: _digest, contentDigest: _content, ...body } = snapshot;
  const olderCell = sealSnapshot({ ...body, cells: snapshot.cells.map((cell) => cell.operation === "d1.list" ? { ...cell, observedAt: at(1) } : cell) });
  assert.throws(() => mergeScans(recovered.snapshot, olderCell, two), { code: "stale" });
});

test("a rejected authority floor leaves the backup unchanged and a valid one hides both scopes after reopening", async (t) => {
  const { snapshot } = await scan({ cloud: demoCloud().list("d1.list", ACCOUNT_B, [db("one")]), scope: two, adapters });
  const nodes = ["acct-a", "acct-b"].map((account) => snapshot.nodes.find((node) => node.kind === "d1_database" && node.account === account)!);
  const folder = mkdtempSync(join(tmpdir(), "inventory-floor-"));
  t.after(() => rmSync(folder, { recursive: true, force: true }));
  const path = join(folder, "source.sqlite");
  const backup = join(folder, "backup.sqlite");
  const origin = new HistoryArchive(path, options);
  origin.append(snapshot);
  origin.revoke({ account: "acct-b" }, at(1));
  origin.restore({ account: "acct-b" }, at(3));
  origin.close();
  copyFileSync(path, backup);
  const floor = [{ subject: { account: "acct-a" }, at: at(2) }, { subject: { account: "acct-b" }, at: at(2) }];
  assert.throws(() => new HistoryArchive(backup, { ...options, expectedHead: origin.head, floor }), { code: "conflict" });
  const unchanged = new HistoryArchive(backup, { ...options, expectedHead: origin.head });
  assert.deepEqual(nodes.map((node) => unchanged.history.stateAt(node.ref, at(0)).status), ["present", "present"]);
  unchanged.close();
  const replacement = new HistoryArchive(backup, { ...options, expectedHead: origin.head,
    floor: [floor[0]!, { subject: { account: "acct-b" }, at: at(4) }] });
  assert.equal(replacement.history.searchAt("", at(0)).matches.length, 0);
  assert.throws(() => replacement.restore({ account: "acct-a" }, at(5)), { code: "conflict" });
  replacement.close();
  const reopened = new HistoryArchive(backup, { ...options, expectedHead: replacement.head });
  t.after(() => reopened.close());
  assert.deepEqual(nodes.map((node) => reopened.history.stateAt(node.ref, at(0)).status), ["not_recorded", "not_recorded"]);
});
