/** A history on disk: it gives the same answers after a restart, and a damaged file is refused. integration: mock */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { copyFileSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { HistoryArchive } from "../../inventory/archive.ts";
import { InventoryError } from "../../inventory/errors.ts";
import { History, MemoryStore } from "../../inventory/history.ts";
import { runIncrement } from "../../inventory/increment.ts";
import type { Snapshot } from "../../inventory/snapshot.ts";
import { ACCOUNT_A, ACCOUNT_B, adaptersWith, allowAll, CANARY, demoCloud, EPOCH, fail, find, fixedClock, scan, scopeA } from "./cloud.ts";

const HOUR = 3_600_000;
const OPTIONS = { maxAgeMs: 24 * HOUR };
const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
const both = scopeA({ accounts: [scopeA().accounts[0]!, { alias: "acct-b", id: ACCOUNT_B, env: "prod", isolation: "dedicated", zones: [] }] });
const refused = (code: string) => (error: unknown): boolean => error instanceof InventoryError && error.code === code;

/** Hour 0: a full scan of two accounts. Hour 1: the first account changes. Hour 2: its queue list fails. */
async function story(): Promise<readonly Snapshot[]> {
  const cloud = demoCloud();
  const out = [(await scan({ cloud, scope: both, clock: fixedClock() })).snapshot];
  const next = async (hours: number): Promise<void> => {
    out.push((await runIncrement({ scope: both, provider: cloud, policy: allowAll, clock: fixedClock(EPOCH + hours * HOUR), integration: "mock", base: out.at(-1)!, accounts: ["acct-a"] }, adaptersWith())).snapshot);
  };
  cloud.rows("queues.list", ACCOUNT_A)[0]!["settings"] = { delivery_delay: 5 };
  await next(1);
  cloud.fault = ({ operation }) => (operation === "queues.list" ? fail("timeout") : undefined);
  await next(2);
  return out;
}
const snapshots = await story();
function place(t: TestContext): string {
  const dir = mkdtempSync(join(tmpdir(), "archive-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return join(dir, "history.sqlite");
}
function filled(path: string, count = snapshots.length): string {
  const archive = new HistoryArchive(path, OPTIONS);
  for (const snapshot of snapshots.slice(0, count)) archive.append(snapshot);
  archive.close();
  return archive.head;
}
const edit = (path: string, sql: string): void => {
  const db = new DatabaseSync(path);
  db.exec(sql);
  db.close();
};

test("after a restart every answer is the one that memory gives", (t) => {
  const path = place(t);
  const memory = new History({ ...OPTIONS, store: new MemoryStore() });
  for (const snapshot of snapshots) memory.append(snapshot);
  const head = filled(path);
  const archive = new HistoryArchive(path, { ...OPTIONS, expectedHead: head });
  t.after(() => archive.close());
  assert.deepEqual(archive.history.versions, memory.versions);
  const refs = new Set(snapshots.flatMap((snapshot) => snapshot.nodes.map((node) => node.ref)));
  let compared = 0;
  for (const ref of refs) for (const hours of [-1, 0, 1, 2, 30]) {
    assert.deepEqual(archive.history.stateAt(ref, at(hours)), memory.stateAt(ref, at(hours)));
    assert.deepEqual(archive.history.eventsOf(ref, at(hours)), memory.eventsOf(ref, at(hours)));
    compared += 1;
  }
  assert.ok(compared > 200);
  assert.equal(archive.history.stateAt(find(snapshots[0]!, "queue", "queue-a").ref, at(2)).status, "unknown", "a failed read stays a failed read on disk");
  assert.equal(statSync(path).mode & 0o077, 0, "only the host's user can read it");
  assert.ok(!readFileSync(path).includes(CANARY));
});

test("an account that was not read again is stored once", (t) => {
  const path = place(t);
  filled(path);
  const db = new DatabaseSync(path);
  t.after(() => db.close());
  assert.deepEqual([db.prepare("SELECT count(*) AS n FROM snapshots").get()!["n"], db.prepare("SELECT count(*) AS n FROM parts").get()!["n"]], [3, 4], "three states of the first account and one of the second");
});

test("revocations and owners survive a restart", (t) => {
  const path = place(t);
  const worker = snapshots[0]!.nodes.find((node) => node.kind === "worker" && node.account === "acct-a")!.ref;
  const first = new HistoryArchive(path, OPTIONS);
  first.append(snapshots[0]!);
  first.assign({ resource: worker, owner: "team-a", basis: "review 1", validFrom: at(0), recordedAt: at(1) });
  first.revoke({ account: "acct-a" }, at(1));
  first.close();
  const second = new HistoryArchive(path, OPTIONS);
  assert.equal(second.history.stateAt(worker, at(0)).status, "not_recorded");
  assert.equal(second.ownership.ownerAt(worker, at(2))?.owner, "team-a");
  second.restore({ account: "acct-a" }, at(2));
  second.close();
  const third = new HistoryArchive(path, OPTIONS);
  t.after(() => third.close());
  assert.equal(third.history.stateAt(worker, at(0)).status, "present");
});

test("a damaged, edited or older file is refused", (t) => {
  const path = place(t);
  const head = filled(path);
  const cases: readonly (readonly [string, (copy: string) => void, string, string?])[] = [
    ["a part is gone", (copy) => edit(copy, "DELETE FROM parts WHERE digest = (SELECT min(digest) FROM parts)"), "unavailable"],
    ["a snapshot is gone", (copy) => edit(copy, "DELETE FROM snapshots WHERE digest = (SELECT min(digest) FROM snapshots)"), "unavailable"],
    ["a manifest was edited", (copy) => edit(copy, "UPDATE snapshots SET manifest = replace(manifest, 'policy-1', 'policy-9')"), "conflict"],
    ["a journal entry was removed", (copy) => edit(copy, "DELETE FROM journal WHERE number = 2"), "conflict"],
    ["a journal entry was edited", (copy) => edit(copy, "UPDATE journal SET entry = replace(entry, 'version', 'revoked') WHERE number = 1"), "conflict"],
    ["the last entries were cut off", (copy) => edit(copy, "DELETE FROM journal WHERE number = 3"), "conflict", head],
    ["the file was cut in half", (copy) => writeFileSync(copy, readFileSync(path).subarray(0, 9000)), "invalid"],
    ["another program's file", (copy) => writeFileSync(copy, "not a database, only some text that is long enough to have a header of its own"), "invalid"],
    ["a later format", (copy) => edit(copy, "PRAGMA user_version = 2"), "invalid"],
  ];
  for (const [name, damage, code, expectedHead] of cases) {
    const copy = `${path}.copy`;
    rmSync(copy, { force: true });
    copyFileSync(path, copy);
    damage(copy);
    assert.throws(() => new HistoryArchive(copy, { ...OPTIONS, ...(expectedHead === undefined ? {} : { expectedHead }) }), refused(code), name);
  }
  // Data swapped under its own name.
  const copy = `${path}.copy`;
  rmSync(copy);
  copyFileSync(path, copy);
  edit(copy, "UPDATE parts SET data = (SELECT data FROM parts ORDER BY digest DESC LIMIT 1)");
  assert.throws(() => new HistoryArchive(copy, OPTIONS), refused("conflict"));
});

test("a write that fails leaves the version before it, and the open archive stops answering", (t) => {
  const path = place(t);
  filled(path, 1);
  edit(path, "CREATE TRIGGER full BEFORE INSERT ON journal BEGIN SELECT RAISE(ABORT, 'disk is full'); END");
  const archive = new HistoryArchive(path, OPTIONS);
  assert.throws(() => archive.append(snapshots[1]!), /disk is full/u);
  assert.throws(() => archive.history, refused("unavailable"));
  assert.throws(() => archive.append(snapshots[1]!), refused("unavailable"));
  archive.close();
  edit(path, "DROP TRIGGER full");
  const again = new HistoryArchive(path, OPTIONS);
  assert.equal(again.history.versions.length, 1);
  assert.equal(again.append(snapshots[1]!).number, 2);
  again.close();
});

test("a killed host loses nothing that was confirmed", (t) => {
  const path = place(t);
  filled(path, 1);
  writeFileSync(`${path}.json`, JSON.stringify(snapshots[1]));
  const script = `
    import { readFileSync } from "node:fs";
    import { HistoryArchive } from ${JSON.stringify(new URL("../../inventory/archive.ts", import.meta.url).href)};
    import { parseSnapshot } from ${JSON.stringify(new URL("../../inventory/snapshot.ts", import.meta.url).href)};
    const archive = new HistoryArchive(${JSON.stringify(path)}, ${JSON.stringify(OPTIONS)});
    archive.append(parseSnapshot(readFileSync(${JSON.stringify(`${path}.json`)}, "utf8")));
    process.kill(process.pid, "SIGKILL");`;
  const child = spawnSync(process.execPath, ["--input-type=module", "-e", script], { encoding: "utf8", timeout: 30_000 });
  assert.equal(child.signal, "SIGKILL", child.stderr);
  const archive = new HistoryArchive(path, OPTIONS);
  assert.equal(archive.history.versions.length, 2);
  archive.close();
});

test("wrong input changes nothing, and two hosts cannot write at once", (t) => {
  const path = place(t);
  const archive = new HistoryArchive(path, OPTIONS);
  t.after(() => archive.close());
  archive.append(snapshots[1]!);
  const { head } = archive;
  assert.throws(() => archive.append(snapshots[0]!), refused("stale"));
  assert.throws(() => archive.append({ ...snapshots[2]!, project: "other" }), InventoryError);
  assert.equal(archive.head, head);
  assert.equal(archive.append(snapshots[2]!).number, 2, "it still works after a refusal");
  assert.throws(() => new HistoryArchive(path, OPTIONS), refused("unavailable"));
});
