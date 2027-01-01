/** Several processes, restarts, wrong clocks and full disks (issue 126). Everything is simulated. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { DAY, HOUR, SignalError, digest } from "../../metrics/basics.ts";
import { CaseRegister } from "../../incident/case.ts";
import { Autonomy, scopeDigest, type HaltCause, type Mode, type OperatorDecision } from "../../automation/autonomy.ts";
import { Engine, type EngineParts, type Receipt } from "../../automation/engine.ts";
import { MonitorStore } from "../../automation/store.ts";
import { Patrol, type PatrolRequest, type PatrolRound } from "../../automation/patrol.ts";
import { RUNBOOK_DIGEST, runbook } from "../../automation/runbooks.ts";
import { BudgetGuard } from "../../cost/budget.ts";
import { money, text } from "../../cost/money.ts";
import { look } from "./evaluate.ts";
import { M, NOW, OWNER, World, declaredOf, scope, type CaseSpec } from "./world.ts";

const reason = (wanted: string) => (e: unknown): boolean => e instanceof SignalError && e.reason === wanted;
const PORT = { consume: () => Promise.resolve(true), stands: () => Promise.resolve(true) };
const SCOPE = scopeDigest(scope());
const PRETEND = { simulated: false, windows: ["a", "b"].map((id) => ({ id, cases: 50, verifiedBps: 9_500, outOfScope: 0, falseActions: 0 })), haltRecoveryBps: 10_000, independentReview: "person-b" };
const inFolder = async (work: (folder: string) => Promise<void>): Promise<void> => {
  const folder = mkdtempSync(join(tmpdir(), "durable-"));
  try { await work(folder); } finally { rmSync(folder, { recursive: true }); }
};
function receipt(id: string, at: number, result: Receipt["result"], fence: number | null, target = "worker-a", change: object = {}): Receipt {
  const body: Omit<Receipt, "digest"> = { id, request: digest(id), at, runbook: "retry_inventory_read", target, mode: "enabled", decision: "d", result, reason: "r", fence, calls: 0, escalate: false, ...change };
  return { ...body, digest: digest(body) };
}
const ids = (receipts: readonly Receipt[]): string[] => receipts.map((r) => `${r.id}:${r.result}`);

/** Starts all processes, lets them go at the same moment, and returns what each said. */
async function together(folder: string, job: string, each: readonly (readonly string[])[]): Promise<unknown[]> {
  const gate = join(folder, `go-${job}-${each.length}-${Math.floor(performance.now())}`);
  const running = each.map((names, i) => new Promise<unknown>((done, fail) => {
    const child = spawn(process.execPath, [new URL("./durable_peer.ts", import.meta.url).pathname, job, join(folder, "m.db"), join(folder, "effects"), gate, `w${i}`, ...names], { stdio: ["ignore", "pipe", "pipe"] });
    let out = "", err = "";
    child.stdout.on("data", (part) => { out += String(part); });
    child.stderr.on("data", (part) => { err += String(part); });
    child.on("close", (_, signal) => { if (signal) done(signal); else if (out) done(JSON.parse(out)); else fail(new Error(err)); });
  }));
  writeFileSync(gate, "");
  return Promise.all(running);
}
function breakBudget(): never { throw new Error("disk"); }

const effectsIn = (folder: string): string[] => (existsSync(join(folder, "effects")) ? readFileSync(join(folder, "effects"), "utf8").trim().split("\n") : []);

test("of four processes with the same three requests, one starts each", () => inFolder(async (folder) => {
  new MonitorStore(join(folder, "m.db"), OWNER).close();
  // One request for each target, so that no cooldown decides instead of the store.
  const asked = ["worker-a", "worker-b", "worker-c"].map((target, i) => `r${i}@${target}`);
  const said = await together(folder, "run", [asked, asked, asked, asked]) as string[][];
  assert.deepEqual(effectsIn(folder).map((line) => line.split(" ")[1]).sort(), ["worker-a", "worker-b", "worker-c"], JSON.stringify(said));
  assert.equal(said.flat().filter((s) => s === "succeeded:independently_confirmed").length, 3);
  const store = new MonitorStore(join(folder, "m.db"), OWNER);
  store.verify();
  for (const [i, target] of ["worker-a", "worker-b", "worker-c"].entries()) {
    const mine = await store.past(`r${i}`, "retry_inventory_read", target, 0);
    assert.equal(mine.filter((r) => r.result === "started").length, 1);
  }
  assert.equal(store.halted(), null, "a duplicate is no reason to stop everything");
  store.close();
}));

test("a process that is killed during the effect is never repeated, whoever asks and however", () => inFolder(async (folder) => {
  assert.deepEqual(await together(folder, "crash", [["r1"]]), ["SIGKILL"]);
  assert.equal(effectsIn(folder).length, 1);
  // The lease is still held, and nobody has judged the crash.
  await together(folder, "run", [["r1"], ["r1", "r2"], ["r3"]]);
  assert.equal(effectsIn(folder).length, 1);
  const store = new MonitorStore(join(folder, "m.db"), OWNER);
  assert.deepEqual(ids(await store.past("x", "retry_inventory_read", "worker-a", NOW + 9 * DAY)), ["r1:started"], "still without an end");
  store.close();
}));

test("a refusal that another process got does not end a run that crashed", async () => {
  const store = new MonitorStore(":memory:", OWNER);
  await store.write(receipt("a", NOW, "started", 1));
  await store.write(receipt("a", NOW + 1, "refused", null, "worker-a", { reason: "lease_held" }));
  await store.write(receipt("z", NOW + 9 * DAY, "refused", null));
  assert.deepEqual(ids(await store.past("x", "retry_inventory_read", "worker-a", NOW + 8 * DAY)), ["a:started", "z:refused"]);
  assert.equal(store.prune(NOW + 9 * DAY, null), 0);
  await store.write(receipt("a", NOW + 2, "refused", 1));
  assert.deepEqual(ids(await store.past("x", "retry_inventory_read", "worker-a", NOW + 8 * DAY)), ["z:refused"]);
  assert.equal(store.prune(NOW + 9 * DAY, null), 0, "the last receipt is young, so the clock of today is in doubt");
  await store.write(receipt("y", NOW + 9 * DAY, "refused", null));
  assert.equal(store.prune(NOW + 9 * DAY, null), 2);
  store.verify();
});

test("the same delivery changes nothing, and another one under the same name is refused", async () => {
  const store = new MonitorStore(":memory:", OWNER), first = receipt("a", NOW, "started", 2);
  await store.write(first); await store.write(first);
  await assert.rejects(store.write(receipt("a", NOW + 1, "started", 3)), reason("request_already_started"));
  await assert.rejects(store.write(receipt("a", NOW + 1, "failed", 2, "worker-a", { request: digest("other") })), reason("request_id_reused"));
  for (const fence of [1, 2, null]) await assert.rejects(store.write(receipt("b", NOW + 1, "started", fence)), reason("lease_outdated"));
  await store.write(receipt("b", NOW + 1, "started", 1, "worker-b"));
  assert.deepEqual(store.verify(), { receipts: 2, dropped: 0 });
});

test("tenants with the same targets never meet, in no part of the memory", () => inFolder(async (folder) => {
  const path = join(folder, "m.db"), mine = new MonitorStore(path, OWNER);
  await mine.write(receipt("a", NOW, "started", 1));
  mine.close();
  for (const other of [{ project: "other", env: "dev" }, { project: "demo-gefi", env: "prod" }]) {
    assert.throws(() => new MonitorStore(path, other), reason("memory_of_other_scope"));
    const theirs = new MonitorStore(join(folder, `${other.project}-${other.env}`), other);
    assert.deepEqual([await theirs.past("a", "retry_inventory_read", "worker-a", 0), theirs.halted(), theirs.load()], [[], null, null]);
    assert.throws(() => engineOn(theirs), reason("receipts_of_other_scope"));
    theirs.close();
  }
  assert.throws(() => new MonitorStore(":memory:", { project: "", env: "dev" }), reason("owner_malformed"));
  const old = new DatabaseSync(join(folder, "old")); old.exec("CREATE TABLE anchor (one INTEGER)"); old.close();
  assert.throws(() => new MonitorStore(join(folder, "old"), OWNER), reason("memory_of_other_form"));
}));

function engineOn(store: MonitorStore, change: Partial<EngineParts> = {}): { engine: Engine; autonomy: Autonomy; runs: string[]; at: (now: number) => void } {
  let now = NOW;
  const autonomy = change.autonomy ?? new Autonomy(RUNBOOK_DIGEST, SCOPE, PORT, store), runs: string[] = [];
  const engine = new Engine({
    scope: () => scope(), principal: "agent-e", worker: "w1", autonomy, leases: store, callCost: money("0.01", "USD"), receipts: store, controller: () => "ready", clock: { now: () => now, sleep: () => Promise.resolve() },
    budget: new BudgetGuard({ project: OWNER.project, limit: money("1", "USD"), maxCalls: 20, approval: "a", expiresAt: NOW + 30 * DAY }, store),
    effects: { preconditions: (id) => Promise.resolve(new Set(runbook(id).preconditions)), run: (_, target) => { runs.push(target); return Promise.resolve("succeeded"); } },
    verifier: { principal: "reader-b", confirm: () => Promise.resolve(true) }, ...change,
  });
  return { engine, autonomy, runs, at: (time) => { now = time; } };
}
let used = 0;
const decide = (to: Mode, at: number, change: Partial<OperatorDecision> = {}): OperatorDecision => ({ reference: `d${(used += 1)}`, operator: "operator-a", to, runbooks: RUNBOOK_DIGEST, scope: SCOPE, issuedAt: at, expiresAt: at + 9 * DAY, ...change });
async function enable(autonomy: Autonomy, at = NOW): Promise<void> { for (const to of ["propose", "shadow", "enabled"] as const) await autonomy.change(decide(to, at), at, PRETEND); }
const ask = (id: string, target = "worker-a") => ({ id, runbook: "retry_inventory_read", revision: 1, target, scope: SCOPE, expiresAt: NOW + 30 * DAY, requestedBy: "monitor" as const });

test("overlapping shadow decisions share a durable cooldown and never run an effect", () => inFolder(async (folder) => {
  const path = join(folder, "m.db"), left = new MonitorStore(path, OWNER), right = new MonitorStore(path, OWNER);
  let arrived = 0, release: () => void = () => undefined;
  const gate = new Promise<void>((ready) => { release = ready; });
  let effects = 0;
  const ports: EngineParts["effects"] = {
    preconditions: async (id) => {
      arrived += 1;
      if (arrived === 2) release();
      await gate;
      return new Set(runbook(id).preconditions);
    },
    run: () => { effects += 1; return Promise.resolve("succeeded"); },
  };
  const a = engineOn(left, { effects: ports }), b = engineOn(right, { effects: ports, worker: "w2" });
  for (const { autonomy } of [a, b]) for (const to of ["propose", "shadow"] as const) await autonomy.change(decide(to, NOW), NOW, PRETEND);
  const decisions = await Promise.all([a.engine.handle(ask("first")), b.engine.handle(ask("second"))]);
  assert.deepEqual(decisions.map((r) => r.result).sort(), ["refused", "would_run"]);
  assert.ok(decisions.some((r) => r.reason === "lease_held" || r.reason === "cooldown"));
  assert.equal(effects, 0);
  left.close(); right.close();
  const reopened = new MonitorStore(path, OWNER), resumed = engineOn(reopened);
  for (const to of ["propose", "shadow"] as const) await resumed.autonomy.change(decide(to, NOW), NOW, PRETEND);
  assert.equal((await resumed.engine.handle(ask("after-restart"))).reason, "cooldown");
  assert.deepEqual(reopened.verify(), { receipts: 3, dropped: 0 });
  reopened.close();
}));

test("scope revoked during shadow preconditions is refused before a predicted effect", async () => {
  const store = new MonitorStore(":memory:", OWNER);
  let revoked = false;
  const observer = engineOn(store, {
    scope: () => scope({ revoked }),
    effects: {
      preconditions: (id) => { revoked = true; return Promise.resolve(new Set(runbook(id).preconditions)); },
      run: () => { assert.fail("shadow invoked an effect"); },
    },
  });
  for (const to of ["propose", "shadow"] as const) await observer.autonomy.change(decide(to, NOW), NOW, PRETEND);
  assert.equal((await observer.engine.handle(ask("revoked"))).reason, "scope_changed");
  assert.equal(store.halted()?.cause, "scope_changed");
});

test("the store refuses a shadow receipt whose lease elapsed or was superseded", async () => {
  const store = new MonitorStore(":memory:", OWNER);
  const key = `${OWNER.project}/${OWNER.env}/retry_inventory_read/worker-a`;
  assert.equal(await store.swap(key, 0, { key, owner: "one", fence: 1, expiresAt: NOW + 1 }), true);
  await assert.rejects(store.write(receipt("late", NOW + 1, "would_run", 1, "worker-a", { mode: "shadow" })), reason("lease_outdated"));
  assert.equal(await store.swap(key, 1, { key, owner: "two", fence: 2, expiresAt: NOW + 5 }), true);
  await assert.rejects(store.write(receipt("old", NOW + 2, "would_run", 1, "worker-a", { mode: "shadow" })), reason("lease_outdated"));
  await store.write(receipt("new", NOW + 2, "would_run", 2, "worker-a", { mode: "shadow" }));
  assert.deepEqual(store.verify(), { receipts: 1, dropped: 0 });
  store.close();
});

test("a clock that is set back frees no limit, and one that runs ahead makes nothing old", async () => {
  const store = new MonitorStore(":memory:", OWNER), s = engineOn(store);
  await enable(s.autonomy);
  s.at(NOW + 2 * HOUR);
  assert.equal((await s.engine.handle(ask("r1"))).result, "succeeded");
  for (const time of [NOW, NOW + HOUR, NOW + 2 * HOUR + 1]) {
    s.at(time);
    assert.equal((await s.engine.handle(ask(`back-${time}`))).reason, "cooldown");
  }
  assert.equal(store.prune(NOW + 900 * DAY, null), 0);
  assert.equal(s.runs.length, 1);
});

test("a full disk stops the automation, and nothing is lost of what was written", () => inFolder(async (folder) => {
  const path = join(folder, "m.db"), store = new MonitorStore(path, OWNER), s = engineOn(store);
  await enable(s.autonomy);
  await s.engine.handle(ask("r1"));
  const before = store.verify();
  // SQLite says that the disk is full when the file may not grow any more.
  const db = new DatabaseSync(path), pages = Number(db.prepare("PRAGMA page_count").get()?.["page_count"]);
  db.close();
  const full = new MonitorStore(path, OWNER, { mostPages: pages });
  const t = engineOn(full, { autonomy: s.autonomy });
  const seen: string[] = [];
  for (let i = 0; i < 200 && s.autonomy.mode !== "halted"; i += 1) {
    t.at(NOW + i);
    seen.push(await t.engine.handle(ask(`n${i}`)).then((r) => r.reason, (e: unknown) => (e instanceof SignalError ? e.reason : "unknown")));
  }
  assert.equal(seen.at(-1), "receipt_not_written");
  assert.deepEqual([s.autonomy.haltedBy, t.runs], ["ledger", []]);
  full.close();
  assert.ok(store.verify().receipts >= before.receipts);
  store.close();
}));

test("a restart keeps the money and the calls that were used, and a stop", () => inFolder(async (folder) => {
  const policy = { project: OWNER.project, limit: money("1", "USD"), maxCalls: 5, approval: "a", expiresAt: NOW + 30 * DAY }, usd = (n: string) => money(n, "USD");
  const path = join(folder, "m.db");
  const next = async (work: (guard: BudgetGuard) => void, change: object = {}): Promise<void> => { const store = new MonitorStore(path, OWNER); work(new BudgetGuard({ ...policy, ...change }, store)); store.verify(); store.close(); return Promise.resolve(); };
  await next((g) => { g.reserve("a", usd("0.4"), 2, NOW); });
  await next((g) => {
    assert.equal(text(g.spent(NOW)), "0.4", "a call that never came back is paid for");
    assert.deepEqual(g.reserve("b", usd("0.7"), 1, NOW), { granted: false, reason: "limit_reached" });
    assert.deepEqual(g.reserve("b", usd("0.1"), 4, NOW), { granted: false, reason: "calls_exhausted" });
    assert.throws(() => g.reserve("a", usd("0"), 1, NOW), reason("reservation_id_reused"));
    g.reserve("tomorrow", usd("0.9"), 5, NOW + DAY);
    assert.deepEqual(g.reserve("back", usd("0.7"), 1, NOW), { granted: false, reason: "limit_reached" });
    g.settle("a", usd("0.5"));
  });
  await next((g) => { assert.deepEqual([g.stopped, g.reserve("c", usd("0"), 1, NOW)], ["cost_above_reservation", { granted: false, reason: "shut_down" }]); });
  await next((g) => { assert.deepEqual([g.stopped, text(g.spent(NOW))], [null, "0.5"]); }, { approval: "newer" });
  const broken = new BudgetGuard(policy, { readBudget: breakBudget, update: breakBudget });
  assert.deepEqual(broken.reserve("a", usd("0"), 1, NOW), { granted: false, reason: "memory_unavailable" });
}));

test("four processes together never go over one budget", () => inFolder(async (folder) => {
  new MonitorStore(join(folder, "m.db"), OWNER).close();
  const said = await together(folder, "budget", Array.from({ length: 4 }, () => Array.from({ length: 10 }, (_, i) => `b${i}`))) as string[][];
  assert.equal(said.flat().filter((s) => s === "granted").length, 20);
}));

test("a budget that cannot be read stops the automation before the effect", async () => {
  const store = new MonitorStore(":memory:", OWNER);
  const s = engineOn(store, { budget: new BudgetGuard({ project: OWNER.project, limit: money("1", "USD"), maxCalls: 5, approval: "a", expiresAt: NOW + DAY }, { readBudget: breakBudget, update: breakBudget }) });
  await enable(s.autonomy);
  assert.equal((await s.engine.handle(ask("r1"))).reason, "budget_memory_unavailable");
  assert.deepEqual([s.runs, s.autonomy.haltedBy], [[], "ledger"]);
});

test("a halt of one process stops the others at once, and each needs its own newer decision", async () => {
  const store = new MonitorStore(":memory:", OWNER), one = engineOn(store), two = engineOn(store);
  await enable(one.autonomy); await enable(two.autonomy);
  one.engine.stop("false_action");
  assert.equal((await two.engine.handle(ask("r1"))).reason, "halted_false_action");
  assert.deepEqual([two.runs, two.autonomy.haltedBy, two.autonomy.decision], [[], "false_action", null]);
  await one.autonomy.change(decide("observe", NOW + 1), NOW + 1);
  assert.deepEqual([await one.autonomy.current(NOW + 2), await two.autonomy.current(NOW + 2)], ["observe", "halted"]);
  // A halt that comes from elsewhere while a decision is checked is newer than the decision.
  let halting: (() => void) | null = (): void => { two.engine.stop("cost"); };
  const slow = new Autonomy(RUNBOOK_DIGEST, SCOPE, { ...PORT, consume: () => { halting?.(); halting = null; return Promise.resolve(true); } }, store);
  await two.autonomy.change(decide("observe", NOW + 3), NOW + 3);
  await assert.rejects(slow.change(decide("propose", NOW + 3), NOW + 3), reason("mode_changed"));
  assert.equal(slow.mode, "halted");
});

test("no change of authority and no doubtful observation leads to an effect", async () => {
  const never = (name: string, change: Partial<EngineParts>, before: (a: Autonomy) => void = () => undefined, now = NOW): Promise<void> => (async () => {
    const store = new MonitorStore(":memory:", OWNER), s = engineOn(store, change);
    await enable(s.autonomy);
    before(s.autonomy); s.at(now);
    const got = await s.engine.handle(ask("r1")).then((r) => r.result, () => "refused");
    assert.deepEqual([got, s.runs], ["refused", []], name);
  })();
  const lose = (after: number, change: object): (() => ReturnType<typeof scope>) => { let asked = 0; return () => ((asked += 1) > after ? scope(change) : scope()); };
  for (const after of [1, 2, 3]) { // The engine looks when it is made, at the request, before the start and after it.
    await never(`revoked after ${after}`, { scope: lose(after, { revoked: true }) });
    await never(`policy after ${after}`, { scope: lose(after, { policyRevision: "policy-2" }) });
  }
  for (const mode of ["read_only", "stopped"] as const) await never(mode, { controller: () => mode });
  for (const met of [() => Promise.resolve(new Set<string>()), () => Promise.reject(new Error("down"))]) await never("preconditions", { effects: { preconditions: met, run: () => { throw new Error("must not run"); } } });
  for (const cause of ["missing_signals", "approval_revoked", "scope_changed", "operator"] satisfies HaltCause[]) await never(cause, {}, (a) => { a.halt(cause, NOW); });
  await never("decision ran out", {}, undefined, NOW + 9 * DAY);
});

test("a backup starts halted, because what came after it is missing", () => inFolder(async (folder) => {
  const store = new MonitorStore(join(folder, "m.db"), OWNER), s = engineOn(store);
  await enable(s.autonomy);
  await s.engine.handle(ask("r1"));
  store.copyTo(join(folder, "copy.db"));
  assert.equal(store.halted(), null);
  store.close();
  const copy = new MonitorStore(join(folder, "copy.db"), OWNER);
  assert.deepEqual(copy.verify(), { receipts: 2, dropped: 0 });
  const again = new Autonomy(RUNBOOK_DIGEST, SCOPE, PORT, copy);
  assert.deepEqual([await again.current(NOW), again.haltedBy], ["halted", "ledger"]);
  await assert.rejects(again.change(decide("observe", NOW), NOW + 1), reason("decision_older_than_halt"));
  copy.close();
}));

// The patrol

const RELEASE: CaseSpec = { id: "p", category: "p", seed: 21, traffic: 20_000, sample: 1, faults: [{ kind: "release", ref: "worker-c", ago: 45, share: 3_000 }] };
type Sight = "sick" | "blind" | "well";
/** A bad release, data that is missing for one round, a recovery that starts late and is not over, and the trouble again. */
const STORY: readonly (readonly [minutes: number, sight: Sight])[] = [[0, "sick"], [10, "sick"], [20, "blind"], [30, "sick"], [90, "well"], [100, "well"], [130, "sick"], [220, "well"], [260, "well"], [300, "well"]];

function observer(store: MonitorStore): { patrol: Patrol; round: (minutes: number, sight: Sight) => Promise<PatrolRound> } {
  const autonomy = new Autonomy(RUNBOOK_DIGEST, SCOPE, PORT, store);
  const patrol = new Patrol({ autonomy, register: new CaseRegister(), declared: () => declaredOf(RELEASE), owner: "operations", repository: "example-owner/example-repo", actor: "agent-e", observer: "reader-b", blindRoundsBeforeHalt: 2, memory: store });
  const round = (minutes: number, sight: Sight): Promise<PatrolRound> => {
    const spec: CaseSpec = sight === "blind" ? { ...RELEASE, missing: ["logs", "probe", "deployments"] } : RELEASE;
    return patrol.round({ at: NOW + minutes * M, look: async () => ({ snapshot: await look(new World(spec, declaredOf(spec), minutes * M, sight === "well")), refused: [] }), jobs: null } satisfies PatrolRequest);
  };
  return { patrol, round };
}

test("a patrol that restarts before every round tells the same as one that never stops", () => inFolder(async (folder) => {
  const steady = new MonitorStore(":memory:", OWNER), whole = observer(steady), kept: PatrolRound[] = [], replayed: PatrolRound[] = [];
  for (const [minutes, sight] of STORY) {
    kept.push(await whole.round(minutes, sight));
    const store = new MonitorStore(join(folder, "m.db"), OWNER);
    replayed.push(await observer(store).round(minutes, sight));
    store.close();
  }
  assert.deepEqual(replayed.map((r) => r.digest), kept.map((r) => r.digest));
  assert.equal(new MonitorStore(join(folder, "m.db"), OWNER).load(), steady.load());
  const stages = kept.map((r) => r.cases.map((c) => c.stage).join("+"));
  assert.ok(stages.includes("relapsed") && stages.includes("stable"), stages.join(" "));
  // One draft when the case is new, and one when it comes back. A recovery and a blind round give none.
  const drafts = kept.flatMap((r, i) => (r.cases.some((c) => c.handoff !== null) ? [i] : []));
  assert.deepEqual(drafts, [0, 6], stages.join(" "));
  assert.ok(kept.every((r) => r.effects === 0));
}));

test("of two observers one tells people, and the other goes on from there", () => inFolder(async (folder) => {
  const path = join(folder, "m.db"), stores = [new MonitorStore(path, OWNER), new MonitorStore(path, OWNER)] as const;
  const [a, b] = [observer(stores[0]), observer(stores[1])];
  const first = await a.round(0, "sick");
  assert.equal(first.cases.filter((c) => c.handoff).length, 1);
  await assert.rejects(b.round(1, "sick"), reason("another_observer_was_faster"));
  assert.deepEqual(b.patrol.last, first);
  const next = await b.round(2, "sick");
  assert.deepEqual([next.state, next.cases.length, next.cases.filter((c) => c.handoff).length, next.escalations], ["observed", 1, 0, []]);
  await assert.rejects(a.round(3, "sick"), reason("another_observer_was_faster"));
  // A round from before the shared one is late news.
  await assert.rejects(a.round(1, "well"), reason("round_not_later"));
  assert.equal((await a.round(4, "sick")).state, "observed");
  assert.equal(stores[0].halted(), null);
  for (const store of stores) { store.verify(); store.close(); }
}));

test("an overlapping round on the same observer leaves one durable handoff", () => inFolder(async (folder) => {
  const path = join(folder, "m.db"), store = new MonitorStore(path, OWNER);
  const { patrol, round } = observer(store);
  const snapshot = await look(new World(RELEASE));
  let finish: (value: { snapshot: typeof snapshot; refused: [] }) => void = () => undefined;
  const pending = new Promise<{ snapshot: typeof snapshot; refused: [] }>((resolve) => { finish = resolve; });
  const first = patrol.round({ at: NOW, look: () => pending, jobs: null });
  const overlap = round(1, "sick").then(() => null, (error: unknown) => error);
  finish({ snapshot, refused: [] });
  assert.equal((await first).cases.filter((c) => c.handoff).length, 1);
  assert.ok(reason("round_in_progress")(await overlap));
  store.close();

  const reopened = new MonitorStore(path, OWNER);
  const resumed = await observer(reopened).round(2, "sick");
  assert.equal(resumed.cases.filter((c) => c.handoff).length, 0);
  assert.deepEqual(reopened.verify(), { receipts: 0, dropped: 0 });
  reopened.close();
}));

test("a failed patrol write returns only the halt, and a restarted observer keeps it", () => inFolder(async (folder) => {
  const path = join(folder, "m.db"), store = new MonitorStore(path, OWNER);
  const interrupted = observer(store);
  await interrupted.round(0, "well");
  const kept = store.load();
  store.save = () => { throw new Error("synthetic disk failure"); };
  const halted = await interrupted.round(1, "sick");
  assert.deepEqual([halted.state, halted.cause, halted.cases.length, halted.effects], ["halted", "ledger", 0, 0]);
  assert.deepEqual(halted.escalations, [{ to: "operations", subject: "automation", reason: "halted_ledger" }]);
  assert.equal(store.load(), kept);
  store.close();

  const reopened = new MonitorStore(path, OWNER);
  const after = await observer(reopened).round(2, "sick");
  assert.deepEqual([after.state, after.cause, after.cases.length, after.effects], ["halted", "ledger", 0, 0]);
  reopened.close();
}));

test("shadow budget reads and refusals leave an earlier approval's halt intact after restart", () => inFolder(async (folder) => {
  const path = join(folder, "m.db"), dollars = money("1", "USD");
  const policy = { project: OWNER.project, limit: dollars, maxCalls: 1, approval: "current", expiresAt: NOW + DAY };
  const initial = new MonitorStore(path, OWNER);
  const original = new BudgetGuard(policy, initial);
  assert.deepEqual(original.reserve("started", dollars, 1, NOW), { granted: true, id: "started" });
  original.shutDown("review_required");
  initial.close();
  const observing = new MonitorStore(path, OWNER);
  const other = new BudgetGuard({ ...policy, approval: "candidate" }, observing);
  assert.equal(text(other.spent(NOW)), "1");
  assert.equal(other.stopped, null);
  assert.deepEqual(other.preview("shadow", dollars, 1, NOW), { granted: false, reason: "calls_exhausted" });
  assert.deepEqual(other.reserve("refused", dollars, 1, NOW), { granted: false, reason: "calls_exhausted" });
  observing.close();
  const reopened = new MonitorStore(path, OWNER);
  try {
    const guard = new BudgetGuard(policy, reopened);
    assert.deepEqual([guard.stopped, guard.preview("repeat", dollars, 1, NOW)], ["review_required", { granted: false, reason: "shut_down" }]);
    reopened.verify();
  } finally { reopened.close(); }
}));
