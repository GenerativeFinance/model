import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, statSync, truncateSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { DAY, HOUR, MINUTE, SignalError, digest } from "../../metrics/basics.ts";
import { CaseRegister } from "../../incident/case.ts";
import { Autonomy } from "../../automation/autonomy.ts";
import { acquire, holds } from "../../automation/lease.ts";
import { MOST_BYTES, MonitorStore, pack, unpack } from "../../automation/store.ts";
import { Patrol, type PatrolMemory, type PatrolParts, type PatrolRequest } from "../../automation/patrol.ts";
import type { Receipt } from "../../automation/engine.ts";
import { look } from "./evaluate.ts";
import { M, NOW, OWNER, World, declaredOf, type CaseSpec } from "./world.ts";

const PORT = { consume: () => Promise.resolve(true), stands: () => Promise.resolve(true) };
const reason = (text: string) => (e: unknown): boolean => e instanceof SignalError && e.reason === text;
const inFolder = async (work: (path: string) => Promise<void>): Promise<void> => {
  const folder = mkdtempSync(join(tmpdir(), "store-"));
  try { await work(join(folder, "monitor.db")); } finally { rmSync(folder, { recursive: true }); }
};
const edit = (path: string, sql: string): void => { const db = new DatabaseSync(path); db.exec(sql); db.close(); };
function receipt(id: string, at: number, result: Receipt["result"], target = "worker-a", fence: number | null = 1): Receipt {
  const body: Omit<Receipt, "digest"> = { id, request: digest(id), at, runbook: "retry_inventory_read", target, mode: "enabled", decision: "d", result, reason: "r", fence, calls: 0, escalate: false };
  return { ...body, digest: digest(body) };
}

test("receipts outlive the process, and a run that was killed stays without an end however old it is", () => inFolder(async (path) => {
  const first = new MonitorStore(path, OWNER);
  await first.write(receipt("a", NOW, "started"));
  await first.write(receipt("a", NOW + 1, "succeeded"));
  await first.write(receipt("a", NOW + 1, "succeeded"));
  first.close();
  assert.equal(statSync(path).mode & 0o777, 0o600);
  const killed = spawnSync(process.execPath, [new URL("./store_peer.ts", import.meta.url).pathname, path, JSON.stringify(receipt("b", NOW + 2, "started", "worker-a", 2))]);
  assert.equal(killed.signal, "SIGKILL");
  const next = new MonitorStore(path, OWNER);
  assert.deepEqual(next.verify(), { receipts: 3, dropped: 0 });
  const past = async (id: string, since: number, target = "worker-a"): Promise<string[]> => (await next.past(id, "retry_inventory_read", target, since)).map((r) => `${r.id}:${r.result}`);
  assert.deepEqual(await past("x", NOW), ["a:started", "a:succeeded", "b:started"]);
  assert.deepEqual(await past("x", NOW + 9 * DAY), ["b:started"]);
  assert.deepEqual(await past("a", NOW + 9 * DAY, "worker-b"), ["a:started", "a:succeeded"]);
  await assert.rejects(next.write({ ...receipt("c", NOW, "failed"), reason: "other" }), reason("receipt_altered"));
  next.close();
}));

test("a receipt that was changed, removed or moved is found, and none is read after that", async () => {
  for (const sql of [
    "UPDATE receipts SET body = replace(body, 'failed', 'succeeded') WHERE seq = 2", "UPDATE receipts SET at = 5 WHERE seq = 2", "DELETE FROM receipts WHERE seq = 2", "DELETE FROM receipts WHERE seq = 3",
    "UPDATE receipts SET seq = 9 WHERE seq = 1", "UPDATE anchor SET kept = 2", "DELETE FROM anchor",
  ]) await inFolder(async (path) => {
    const store = new MonitorStore(path, OWNER);
    for (const [i, id] of ["a", "b", "c"].entries()) await store.write(receipt(id, NOW + i, "failed"));
    store.close();
    edit(path, sql);
    const next = new MonitorStore(path, OWNER);
    assert.throws(() => next.verify(), reason("memory_damaged"), sql);
    await assert.rejects(next.past("a", "retry_inventory_read", "worker-a", 0), reason("memory_damaged"), sql);
    next.close();
  });
  await inFolder((path) => { writeFileSync(path, "not a database, only text".repeat(50)); assert.throws(() => new MonitorStore(path, OWNER)); return Promise.resolve(); });
  await inFolder((path) => { new MonitorStore(path, OWNER).close(); truncateSync(path, 5_000); assert.throws(() => new MonitorStore(path, OWNER).verify()); return Promise.resolve(); });
});

test("old receipts go, but never a young one or a start without an end that nobody has judged", async () => {
  const store = new MonitorStore(":memory:", OWNER);
  await store.write(receipt("a", NOW, "started"));
  await store.write(receipt("a", NOW + 1, "failed"));
  await store.write(receipt("b", NOW + 2, "started", "worker-a", 2));
  await store.write(receipt("c", NOW + 3, "refused"));
  await store.write(receipt("d", NOW + 5 * DAY, "refused"));
  assert.throws(() => store.prune(NOW, null, DAY), reason("retention_too_short"));
  assert.throws(() => store.prune(NOW, null, Number.NaN), reason("retention_too_short"));
  assert.equal(store.prune(NOW + DAY, null), 0);
  assert.equal(store.prune(NOW + 5 * DAY, null), 2);
  assert.equal(store.prune(NOW + 5 * DAY, NOW + 2), 0);
  assert.deepEqual(store.verify(), { receipts: 3, dropped: 2 });
  assert.equal(store.prune(NOW + 5 * DAY, NOW + DAY), 2);
  await store.write(receipt("e", NOW + 5 * DAY, "refused"));
  assert.deepEqual(store.verify(), { receipts: 2, dropped: 4 });
});

test("a lease has one holder across processes, and a fence never goes back", () => inFolder(async (path) => {
  const one = new MonitorStore(path, OWNER), two = new MonitorStore(path, OWNER);
  const lease = (await acquire(one, "k", "w1", NOW, MINUTE))!;
  assert.equal(await acquire(two, "k", "w2", NOW + 1, MINUTE), null);
  const next = (await acquire(two, "k", "w2", NOW + MINUTE, MINUTE))!;
  assert.deepEqual([await holds(one, lease, NOW + MINUTE), await holds(one, next, NOW + MINUTE), next.fence], [false, true, 2]);
  assert.equal(await one.swap("k", 2, { ...lease, fence: 1 }), false);
  one.close(); two.close();
}));

test("a halt outlives the process, keeps its first cause, and ends only with a newer decision", () => inFolder(async (path) => {
  const port = { consume: () => Promise.resolve(true), stands: () => Promise.resolve(true) };
  let store = new MonitorStore(path, OWNER);
  const next = (): Autonomy => { store.close(); store = new MonitorStore(path, OWNER); return new Autonomy("r", "s", port, store); };
  const first = new Autonomy("r", "s", port, store);
  first.halt("cost", NOW); first.halt("operator", NOW + 1);
  const second = next(), decision = { reference: "d", operator: "operator-a", to: "observe" as const, runbooks: "r", scope: "s", issuedAt: NOW, expiresAt: NOW + DAY };
  assert.deepEqual([second.mode, second.haltedBy], ["halted", "cost"]);
  await assert.rejects(second.change(decision, NOW + HOUR), reason("decision_older_than_halt"));
  await second.change({ ...decision, issuedAt: NOW + MINUTE }, NOW + HOUR);
  assert.equal(next().mode, "observe");
  store.close();
  const broken = { halted: () => { throw new Error("disk"); }, remember: () => { throw new Error("disk"); } }, dark = new Autonomy("r", "s", port, broken);
  assert.deepEqual([dark.mode, dark.haltedBy], ["halted", "ledger"]);
  assert.deepEqual([await dark.current(NOW), dark.haltKept], ["halted", false]);
  await assert.rejects(dark.change({ ...decision, issuedAt: NOW + MINUTE }, NOW + HOUR), reason("halt_not_cleared"));
  assert.equal(dark.mode, "halted");
}));

test("a halt, a lease or the patrol that was removed or changed by hand is found", async () => {
  for (const sql of ["DELETE FROM halts", "UPDATE halts SET at = 0", "INSERT INTO halts (cause, at) VALUES (NULL, NULL)", "DELETE FROM leases", "UPDATE leases SET fence = 9", "DELETE FROM patrol", "UPDATE patrol SET body = 'x'", "DELETE FROM anchor"]) await inFolder(async (path) => {
    const store = new MonitorStore(path, OWNER);
    store.remember({ cause: "false_action", at: NOW });
    await acquire(store, "k", "w", NOW, MINUTE);
    store.save("body");
    store.verify();
    store.close();
    edit(path, sql);
    const next = new MonitorStore(path, OWNER);
    assert.throws(() => next.verify(), reason("memory_damaged"), sql);
    if (sql.includes("halts") || sql.includes("anchor")) assert.deepEqual([new Autonomy("r", "s", PORT, next).haltedBy], ["ledger"], sql);
    if (sql.includes("leases")) await assert.rejects(acquire(next, "k", "w2", NOW + HOUR, MINUTE), reason("memory_damaged"), sql);
    next.close();
  });
});

test("after damage only a decision made since then ends the halt, also after more restarts", () => inFolder(async (path) => {
  let store = new MonitorStore(path, OWNER);
  await start(store).round(0);
  store.close();
  edit(path, "UPDATE patrol SET body = 'x'");
  const decide = (issuedAt: number) => ({ reference: "d", operator: "operator-a", to: "observe" as const, runbooks: "r", scope: "s", issuedAt, expiresAt: issuedAt + DAY });
  const open = (): Autonomy => { const autonomy = new Autonomy("r", "s", PORT, store); start(store, { autonomy }); return autonomy; };
  store = new MonitorStore(path, OWNER);
  await assert.rejects(open().change(decide(NOW - 20 * HOUR), NOW), reason("decision_older_than_halt"));
  store.close(); store = new MonitorStore(path, OWNER);
  const again = open();
  await assert.rejects(again.change(decide(NOW), NOW + HOUR), reason("decision_older_than_halt"));
  await again.change(decide(NOW + MINUTE), NOW + HOUR);
  assert.equal(again.mode, "observe");
  store.close();
}));

test("a halt that could not be stored is told, and stored as soon as that works", async () => {
  let down = true, kept: unknown = null;
  const memory = { halted: () => null, remember: (halt: unknown) => { if (down) throw new Error("disk"); kept = halt; } };
  const autonomy = new Autonomy("r", "s", PORT, memory), { round } = start({ load: () => null, save: () => undefined }, { autonomy });
  autonomy.halt("false_action", NOW - 1);
  assert.ok((await round(0)).escalations.some((e) => e.reason === "halt_not_stored"));
  down = false;
  await round(10);
  assert.deepEqual([autonomy.haltKept, kept], [true, { cause: "false_action", at: NOW - 1 }]);
});

test("maps, sets and large integers come back as they were, and other things are refused", () => {
  const value = { a: new Map([["x", new Set([1, 2])]]), b: [10n ** 20n, null], c: "text" };
  assert.deepEqual(unpack(pack(value)), value);
  assert.throws(() => pack({ a: Number.NaN }), reason("value_not_storable"));
  assert.throws(() => pack({ a: () => 1 }), reason("value_not_storable"));
  for (const text of ["{", '{"$is":"other","of":1}', '{"$is":"map","of":1}']) assert.throws(() => unpack(text), reason("memory_damaged"));
});

const spec: CaseSpec = { id: "p", category: "p", seed: 21, traffic: 20_000, sample: 1, faults: [{ kind: "release", ref: "worker-c", ago: 45, share: 3_000 }] };
const other: CaseSpec = { ...spec, faults: [{ kind: "permission", ref: "worker-a", ago: 45, share: 3_000 }] };
function start(memory: PatrolMemory, change: Partial<PatrolParts> = {}) {
  const autonomy = new Autonomy("r", "s", { consume: () => Promise.resolve(true), stands: () => Promise.resolve(true) }), register = new CaseRegister();
  const patrol = new Patrol({ autonomy, register, declared: () => declaredOf(spec), owner: "operations", repository: "example-owner/example-repo", actor: "agent-e", observer: "reader-b", blindRoundsBeforeHalt: 2, memory, ...change });
  const round = (minutes: number, s: CaseSpec = spec, ended = false): ReturnType<Patrol["round"]> =>
    patrol.round({ at: NOW + minutes * M, look: async () => ({ snapshot: await look(new World(s, declaredOf(s), minutes * M, ended)), refused: [] }), jobs: null } satisfies PatrolRequest);
  return { autonomy, register, patrol, round };
}

test("the last round is stored before anyone hears of it, and a person can close a case after a restart", async () => {
  const store = new MonitorStore(":memory:", OWNER), first = start(store), round = await first.round(0);
  const second = start(store);
  assert.deepEqual(second.patrol.last, round);
  const name = round.cases[0]?.case ?? "";
  second.register.close(name, NOW + M, { by: "operator-a", role: "person", recovery: "recovered" });
  await second.round(10);
  assert.deepEqual([second.register.get(name)?.reopened, start(store).register.get(name)?.reopened], [1, 1]);
  await assert.rejects(start(store).round(10), reason("round_not_later"));
});

test("a memory that cannot be written halts the patrol, and so does one of an unknown form", async () => {
  const full = start({ load: () => null, save: () => { throw new Error("disk"); } }), round = await full.round(0);
  assert.deepEqual([round.state, round.cause, round.cases.length, full.autonomy.mode], ["halted", "ledger", 0, "halted"]);
  const saved: string[] = [], odd = start({ load: () => pack({ contract: "other" }), save: (body) => { saved.push(body); } });
  assert.deepEqual([odd.autonomy.haltedBy, (await odd.round(0)).state, saved.length], ["ledger", "halted", 0]);
  const store = new MonitorStore(":memory:", OWNER);
  assert.throws(() => store.save("x".repeat(MOST_BYTES + 1)), reason("memory_full"));
});

test("the memory stays small, and an open case is never dropped for a new one", async () => {
  let size = 0;
  const memory: PatrolMemory = { load: () => null, save: (body) => { size = body.length; } };
  const tight = start(memory, { mostCases: 1 });
  await tight.round(0);
  const both: CaseSpec = { ...spec, faults: [...spec.faults, ...other.faults] }, second = await tight.round(10, both);
  assert.equal(second.cases.length, 2);
  assert.deepEqual(second.escalations.filter((e) => e.subject === "monitoring").map((e) => e.reason), ["too_many_cases"]);
  // A stable case makes room.
  const calm = start(memory, { mostCases: 1 });
  for (const at of [0, 60, 100]) await calm.round(at, spec, at > 0);
  const replaced = await calm.round(110, other);
  assert.deepEqual([replaced.cases.length, replaced.cases[0]?.refs.includes("worker-a")], [1, true]);
  // After a quiet week nothing is left of a case that was stable.
  const week = start(memory);
  for (const at of [0, 60, 100]) await week.round(at, spec, at > 0);
  const before = size;
  assert.deepEqual((await week.round(8 * 24 * 60, { ...spec, faults: [] })).cases, []);
  assert.ok(size < before && before < 100_000, `${size} ${before}`);
});
