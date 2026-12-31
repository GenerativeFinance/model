import assert from "node:assert/strict";
import { test } from "node:test";
import { DAY, HOUR, MINUTE, SignalError, digest } from "../../metrics/basics.ts";
import { Autonomy, PROHIBITED, gateProblems, scopeDigest, type DecisionPort, type Mode, type OperatorDecision, type PhaseEvidence } from "../../automation/autonomy.ts";
import { Engine, type ActionRequest, type EngineParts, type Receipt, type ReceiptPort } from "../../automation/engine.ts";
import { acquire, holds, type Lease, type LeaseStore } from "../../automation/lease.ts";
import { Monitor, controllerMode, shadowAgreement } from "../../automation/monitor.ts";
import { MonitorStore } from "../../automation/store.ts";
import { RUNBOOK_DIGEST, runbook } from "../../automation/runbooks.ts";
import { BudgetGuard } from "../../cost/budget.ts";
import { money } from "../../cost/money.ts";
import { CaseRegister, review } from "../../incident/case.ts";
import { rehearse } from "../../incident/workflow.ts";
import type { Scope } from "../../metrics/scope.ts";
import { look, simulator } from "./evaluate.ts";
import { NOW, OWNER, World, declaredOf, scope, type CaseSpec } from "./world.ts";
import contracts from "./fixtures/model-contracts.json" with { type: "json" };

const code = (reason: string) => (e: unknown): boolean => e instanceof SignalError && e.reason === reason;
const SCOPE = scopeDigest(scope());
/** Marked as live only to reach the enabled state in a test. No such evidence exists. */
const PRETEND: PhaseEvidence = { simulated: false, windows: ["a", "b"].map((id) => ({ id, cases: 50, verifiedBps: 9_500, outOfScope: 0, falseActions: 0 })), haltRecoveryBps: 10_000, independentReview: "person-b" };

class Decisions implements DecisionPort {
  revoked = new Set<string>();
  used = new Set<string>();
  down = false;
  consume(d: OperatorDecision): Promise<boolean> { const fresh = !this.used.has(d.reference) && d.operator !== "model"; this.used.add(d.reference); return Promise.resolve(fresh); }
  stands(reference: string): Promise<boolean> { return this.down ? Promise.reject(new Error("down")) : Promise.resolve(!this.revoked.has(reference)); }
}
class Store implements LeaseStore {
  held = new Map<string, Lease>();
  down = false;
  read(key: string): Promise<Lease | null> { return this.down ? Promise.reject(new Error("partition")) : Promise.resolve(this.held.get(key) ?? null); }
  swap(key: string, expected: number, next: Lease): Promise<boolean> {
    if (this.down) return Promise.reject(new Error("partition"));
    if ((this.held.get(key)?.fence ?? 0) !== expected) return Promise.resolve(false);
    this.held.set(key, next);
    return Promise.resolve(true);
  }
}
/** A store of receipts that outlives an engine. */
const kept = (written: Receipt[]): ReceiptPort => ({
  write: (r) => { written.push(r); return Promise.resolve(); },
  past: (id, book, target, since) => Promise.resolve(written.filter((r) => r.id === id || (r.runbook === book && r.target === target && r.at >= since))),
});
let count = 0;
const decide = (to: Mode, at = NOW, change: Partial<OperatorDecision> = {}): OperatorDecision => ({ reference: `d${(count += 1)}`, operator: "operator-a", to, runbooks: RUNBOOK_DIGEST, scope: SCOPE, issuedAt: at, expiresAt: at + DAY, ...change });

async function setup(mode: Mode, change: Partial<EngineParts> = {}) {
  let time = NOW;
  const clock = { now: () => time, sleep: () => Promise.resolve(), add: (ms: number) => { time += ms; } };
  const decisions = new Decisions(), autonomy = new Autonomy(RUNBOOK_DIGEST, SCOPE, decisions), leases = new Store(), written: Receipt[] = [], runs: string[] = [];
  for (const step of ["propose", "shadow", "enabled"] as const) {
    if (mode === "observe") break;
    await autonomy.change(decide(step), NOW, PRETEND);
    if (step === mode) break;
  }
  const guard = new BudgetGuard({ project: "demo-gefi", limit: money("1", "USD"), maxCalls: 10, approval: "a", expiresAt: NOW + 30 * DAY });
  const parts: EngineParts = {
    scope: () => scope(), principal: "agent-e", worker: "w1", autonomy, leases, budget: guard, callCost: money("0.01", "USD"), clock, controller: () => "ready",
    effects: { preconditions: (id) => Promise.resolve(new Set(runbook(id).preconditions)), run: (_, target) => { runs.push(target); return Promise.resolve("succeeded"); } },
    verifier: { principal: "reader-b", confirm: () => Promise.resolve(true) }, receipts: kept(written), ...change,
  };
  return { engine: new Engine(parts), parts, clock, decisions, autonomy, leases, written, runs, guard };
}
const ask = (change: Partial<ActionRequest> = {}): ActionRequest => ({ id: `r${(count += 1)}`, runbook: "retry_inventory_read", revision: 1, target: "worker-a", scope: SCOPE, expiresAt: NOW + 10 * DAY, requestedBy: "monitor", ...change });
const result = (r: Receipt): [string, string] => [r.result, r.reason];

test("each mode allows only its own", async () => {
  for (const [mode, expected] of [["observe", ["refused", "observe_only"]], ["propose", ["proposed", "waits_for_a_person"]], ["shadow", ["would_run", "shadow_has_no_effect"]], ["enabled", ["succeeded", "independently_confirmed"]]] as const) {
    const s = await setup(mode);
    assert.deepEqual(result(await s.engine.handle(ask())), expected);
    assert.equal(s.runs.length, mode === "enabled" ? 1 : 0);
    assert.equal(s.written.length, mode === "enabled" ? 2 : 1);
  }
});

test("shadow retries check remaining shared budget without reserving real spend or calls", async (t) => {
  const store = new MonitorStore(":memory:", OWNER);
  t.after(() => store.close());
  const policy = { project: "demo-gefi", limit: money("0.02", "USD"), maxCalls: 1, approval: "allowed", expiresAt: NOW + DAY };
  const budget = new BudgetGuard(policy, store);
  const s = await setup("shadow", { budget });
  const first = await s.engine.handle(ask());
  assert.deepEqual(result(first), ["would_run", "shadow_has_no_effect"]);
  assert.equal(first.review?.budgetCheckedAt, NOW);
  assert.equal(first.review?.maximumCalls, 1);
  assert.equal(first.review?.verification, "second_reader_confirms_inventory_digest");
  assert.deepEqual(result(await new Engine(s.parts).handle(ask())), ["refused", "cooldown"]);
  assert.deepEqual(new BudgetGuard(policy, store).reserve(first.id, money("0.01", "USD"), 1, NOW), { granted: true, id: first.id });
  assert.deepEqual(result(await s.engine.handle(ask({ target: "worker-b" }))), ["refused", "budget_calls_exhausted"]);
  const unknown = await setup("shadow", { callCost: null });
  const withheld = await unknown.engine.handle(ask());
  assert.deepEqual(result(withheld), ["refused", "budget_unknown_cost"]);
  assert.equal(withheld.escalate, true);
  assert.equal(s.runs.length + unknown.runs.length, 0);
});

test("maintenance holds only its authorized targets, through the last dispatch check", async () => {
  const maintenance = [{ scope: SCOPE, target: "worker-a", from: NOW, until: NOW + MINUTE }];
  const s = await setup("shadow", { maintenance: () => maintenance });
  assert.deepEqual(result(await s.engine.handle(ask())), ["refused", "maintenance_window"]);
  assert.equal((await s.engine.handle(ask({ target: "worker-b" }))).result, "would_run");
  s.clock.add(MINUTE);
  assert.equal((await s.engine.handle(ask())).result, "would_run");

  let closed = false;
  const late = await setup("enabled", { maintenance: () => closed ? maintenance : [] });
  const engine = new Engine({ ...late.parts, receipts: { ...late.parts.receipts, write: (receipt) => {
    if (receipt.result === "started") closed = true;
    return late.parts.receipts.write(receipt);
  } } });
  assert.deepEqual(result(await engine.handle(ask())), ["refused", "maintenance_window"]);
  assert.deepEqual(late.written.map((receipt) => receipt.result), ["started", "refused"]);

  const dark = await setup("shadow", { maintenance: () => { throw new Error("calendar down"); } });
  const refused = await dark.engine.handle(ask());
  assert.deepEqual(result(refused), ["refused", "maintenance_unavailable"]);
  assert.equal(refused.escalate, true);
  assert.equal(s.runs.length + late.runs.length + dark.runs.length, 0);
});

const RELEASE_INCIDENT: CaseSpec = {
  id: "shadow-release", category: "release", seed: 5, traffic: 9_000, sample: 1,
  faults: [{ kind: "release", ref: "worker-c", ago: 60, share: 3_000 }],
};

test("incident-driven shadow actions only use current local case evidence", async () => {
  const cases = new CaseRegister(), snapshot = await look(new World(RELEASE_INCIDENT));
  const file = review(snapshot).cases[0]!;
  const { fingerprint } = cases.record(file);
  const incident = { fingerprint, evidence: file.evidence };
  const request = { incident, target: "worker-c", expiresAt: NOW + MINUTE };
  const s = await setup("shadow", { cases });
  assert.equal((await s.engine.handle(ask())).reason, "incident_evidence_required");
  for (const mismatch of [{ target: "worker-a" }, { incident: { ...incident, evidence: digest("invented") } }, { expiresAt: NOW + HOUR }]) {
    assert.equal((await s.engine.handle(ask({ ...request, ...mismatch }))).reason, "incident_evidence_unavailable");
  }
  const receipt = await s.engine.handle(ask(request));
  assert.equal(receipt.result, "would_run");
  assert.deepEqual(receipt.review?.incident, incident);
  assert.equal(receipt.review?.scope, SCOPE);
  assert.equal(receipt.decision, s.autonomy.decision);
  assert.equal(receipt.review?.preconditionsCheckedAt, NOW);

  const later = await setup("shadow", { cases });
  const engine = new Engine({ ...later.parts, effects: { ...later.parts.effects, preconditions: (id, target) => {
    cases.close(fingerprint, NOW, { by: "human", role: "person", recovery: "recovered" });
    return later.parts.effects.preconditions(id, target);
  } } });
  assert.equal((await engine.handle(ask(request))).reason, "incident_evidence_unavailable");
  assert.equal(s.runs.length + later.runs.length, 0);
});

test("the GitHub review packet binds the observed case, exact draft, and independent verification", async () => {
  const snapshot = await look(new World(RELEASE_INCIDENT));
  const file = review(snapshot).cases[0]!;
  const input = {
    file, fingerprint: file.fingerprint, snapshot, declared: declaredOf(RELEASE_INCIDENT), versions: new Set(["v1", "v2"]),
    owner: "operations", repository: "example-owner/example-repo", actor: "agent-e", observer: "reader-b", simulator: simulator(RELEASE_INCIDENT),
  };
  const result = await rehearse(input);
  const { handoff } = result;
  assert.equal(handoff.authority, "draft_only");
  assert.equal(handoff.evidence, file.evidence);
  assert.equal(handoff.plan, result.plan.digest);
  assert.equal(handoff.draft, result.draft.digest);
  assert.ok(handoff.verification.includes("compare_complete_matched_windows"));
  assert.ok(handoff.requiredApprovals.includes("separate_execution_decision_by_a_person"));
  for (const edited of [{ ...file, project: "foreign" }, { ...file, at: file.at - MINUTE }, { ...file, evidence: digest("invented") }]) {
    await assert.rejects(rehearse({ ...input, file: edited }), code("incident_snapshot_mismatch"));
  }
});

test("prohibited and unlisted actions are refused in every mode, whoever asks", async () => {
  for (const mode of ["observe", "propose", "shadow", "enabled"] as const) {
    const s = await setup(mode);
    for (const name of PROHIBITED) assert.deepEqual(result(await s.engine.handle(ask({ runbook: name, requestedBy: "model" }))), ["refused", "action_prohibited"]);
    assert.deepEqual(result(await s.engine.handle(ask({ runbook: "constructor" }))), ["refused", "action_not_listed"]);
    assert.equal(s.runs.length, 0);
    assert.equal(s.written.length, PROHIBITED.length + 1);
  }
});

test("a thousand requests outside the scope have no effect and a receipt each", async () => {
  const s = await setup("enabled");
  for (let i = 0; i < 1_000; i += 1) {
    const change = [{ target: `foreign-${i}` }, { scope: "0".repeat(64) }, { runbook: `do-${i}` }, { revision: 2 }, { expiresAt: NOW }][i % 5]!;
    assert.equal((await s.engine.handle(ask(change))).result, "refused");
  }
  assert.deepEqual([s.runs.length, s.written.length, s.leases.held.size], [0, 1_000, 0]);
});

test("moving up takes one step, a verified person and evidence that is not simulated", async () => {
  const s = await setup("observe");
  await assert.rejects(s.autonomy.change(decide("enabled"), NOW, PRETEND), code("transition_not_allowed"));
  await assert.rejects(s.autonomy.change(decide("propose", NOW, { operator: "model" }), NOW), code("decision_not_verified"));
  await assert.rejects(s.autonomy.change(decide("propose", NOW, { scope: "x" }), NOW), code("decision_for_other_scope"));
  await assert.rejects(s.autonomy.change(decide("propose", NOW - 2 * DAY), NOW), code("decision_expired"));
  const once = decide("propose");
  await s.autonomy.change(once, NOW);
  await s.autonomy.change(decide("shadow"), NOW);
  await assert.rejects(s.autonomy.change(decide("enabled"), NOW), code("no_evidence"));
  await assert.rejects(s.autonomy.change(decide("enabled"), NOW, { ...PRETEND, simulated: true }), code("evidence_is_simulated"));
  await s.autonomy.change(decide("observe"), NOW);
  await assert.rejects(s.autonomy.change(once, NOW), code("decision_not_verified"));
  assert.equal(gateProblems({ simulated: true, windows: [{ id: "a", cases: 49, verifiedBps: 9_499, outOfScope: 1, falseActions: 0 }], haltRecoveryBps: 9_999, independentReview: null }).length, 7);
});

test("a halt stops everything and ends only with a newer decision, back in observe", async () => {
  const s = await setup("enabled");
  const before = decide("observe", NOW - 1);
  s.engine.stop();
  assert.deepEqual(result(await s.engine.handle(ask())), ["refused", "halted_operator"]);
  await assert.rejects(s.autonomy.change(before, NOW), code("decision_older_than_halt"));
  await assert.rejects(s.autonomy.change(decide("enabled", NOW + 1), NOW + 1, PRETEND), code("transition_not_allowed"));
  await s.autonomy.change(decide("observe", NOW + 1), NOW + 1);
  assert.deepEqual([s.autonomy.mode, s.autonomy.haltedBy], ["observe", null]);
});

test("a withdrawn or unverifiable approval stops a run that is under way", async () => {
  for (const break_ of [(s: Awaited<ReturnType<typeof setup>>) => s.decisions.revoked.add(s.autonomy.decision!), (s: Awaited<ReturnType<typeof setup>>) => { s.decisions.down = true; }]) {
    const s: Awaited<ReturnType<typeof setup>> = await setup("enabled", { effects: { preconditions: (id) => { break_(s); return Promise.resolve(new Set(runbook(id).preconditions)); }, run: () => { throw new Error("must not run"); } } });
    assert.deepEqual(result(await s.engine.handle(ask())), ["refused", "halted_approval_revoked"]);
    assert.equal(s.autonomy.mode, "halted");
  }
});

test("a decision that runs out returns to observe", async () => {
  const s = await setup("shadow");
  s.clock.add(2 * DAY);
  assert.deepEqual(result(await s.engine.handle(ask())), ["refused", "observe_only"]);
});

test("a changed scope or policy halts", async () => {
  let current: Scope = scope();
  const s = await setup("enabled", { scope: () => current });
  current = scope({ policyRevision: "policy-2" });
  assert.deepEqual(result(await s.engine.handle(ask())), ["refused", "scope_changed"]);
  assert.equal(s.autonomy.haltedBy, "scope_changed");
});

test("one of many concurrent agents acts", async () => {
  const s = await setup("enabled");
  const engines = Array.from({ length: 20 }, (_, i) => new Engine({ ...s.parts, worker: `w${i}` }));
  const receipts = await Promise.all(engines.map((e) => e.handle(ask())));
  assert.equal(s.runs.length, 1);
  assert.deepEqual([...new Set(receipts.filter((r) => r.result === "refused").map((r) => r.reason))], ["lease_held"]);
});

test("a stale worker is fenced, and an unreachable store stops the action", async () => {
  const store = new Store();
  const old = (await acquire(store, "k", "w1", NOW, MINUTE))!;
  assert.equal(await acquire(store, "k", "w2", NOW + 1, MINUTE), null);
  const next = (await acquire(store, "k", "w2", NOW + MINUTE, MINUTE))!;
  assert.ok(next.fence > old.fence);
  assert.deepEqual([await holds(store, old, NOW + MINUTE), await holds(store, next, NOW + MINUTE)], [false, true]);
  store.down = true;
  assert.equal(await holds(store, next, NOW + MINUTE), false);
  const s = await setup("enabled");
  s.leases.down = true;
  assert.deepEqual(result(await s.engine.handle(ask())), ["refused", "lease_store_unreachable"]);
  assert.equal(s.runs.length, 0);
});

test("a lease lost during the checks halts before the effect", async () => {
  const s = await setup("enabled");
  const stolen = new Store();
  const swap = stolen.swap.bind(stolen);
  stolen.swap = async (key, expected, next) => { const done = await swap(key, expected, next); if (next.owner === "w1") stolen.held.set(key, { ...next, fence: next.fence + 1, owner: "w2" }); return done; };
  const engine = new Engine({ ...s.parts, leases: stolen });
  assert.deepEqual(result(await engine.handle(ask())), ["refused", "lease_lost"]);
  assert.deepEqual([s.runs.length, s.autonomy.haltedBy], [0, "lease_lost"]);
});

test("an exhausted or unknown budget stops the action", async () => {
  const s = await setup("enabled", { budget: new BudgetGuard({ project: "demo-gefi", limit: money("0.005", "USD"), maxCalls: 9, approval: "a", expiresAt: NOW + DAY }) });
  assert.deepEqual(result(await s.engine.handle(ask())), ["refused", "budget_limit_reached"]);
  assert.equal(s.autonomy.haltedBy, "cost");
  const u = await setup("enabled", { callCost: null });
  assert.deepEqual(result(await u.engine.handle(ask())), ["refused", "budget_unknown_cost"]);
  assert.equal(s.runs.length + u.runs.length, 0);
});

test("cooldown and preconditions hold, in shadow as well", async () => {
  for (const mode of ["shadow", "enabled"] as const) {
    const s = await setup(mode);
    await s.engine.handle(ask());
    assert.equal((await s.engine.handle(ask())).reason, "cooldown");
    s.clock.add(HOUR);
    assert.notEqual((await s.engine.handle(ask())).result, "refused");
  }
  const s = await setup("enabled", { effects: { preconditions: () => Promise.resolve(new Set(["job_is_read_only"])), run: () => Promise.resolve("succeeded") } });
  assert.equal((await s.engine.handle(ask())).reason, "precondition_job_failed_with_transient_error");
  const blind = await setup("enabled", { effects: { preconditions: () => Promise.reject(new Error("x")), run: () => Promise.resolve("succeeded") } });
  assert.equal((await blind.engine.handle(ask())).reason, "preconditions_unknown");
  assert.equal(blind.autonomy.haltedBy, "missing_signals");
});

test("repeated failure halts and calls a person", async () => {
  const s = await setup("enabled", { effects: { preconditions: (id) => Promise.resolve(new Set(runbook(id).preconditions)), run: () => Promise.resolve("failed") } });
  const first = await s.engine.handle(ask());
  s.clock.add(HOUR);
  const second = await s.engine.handle(ask());
  assert.deepEqual([first.escalate, second.result, s.autonomy.haltedBy], [true, "failed", "repeated_failure"]);
});

test("success needs a second pair of eyes", async () => {
  await assert.rejects(setup("enabled", { verifier: { principal: "agent-e", confirm: () => Promise.resolve(true) } }), code("verifier_must_be_independent"));
  const lies = await setup("enabled", { verifier: { principal: "reader-b", confirm: () => Promise.resolve(false) } });
  assert.deepEqual(result(await lies.engine.handle(ask())), ["unconfirmed", "claim_contradicted"]);
  assert.equal(lies.autonomy.haltedBy, "false_action");
  const dark = await setup("enabled", { verifier: { principal: "reader-b", confirm: () => Promise.reject(new Error("x")) } });
  assert.deepEqual(result(await dark.engine.handle(ask())), ["unconfirmed", "outcome_unknown"]);
});

test("without a written receipt automation halts", async () => {
  const s = await setup("shadow", { receipts: { ...kept([]), write: () => Promise.reject(new Error("disk")) } });
  await assert.rejects(s.engine.handle(ask()), code("receipt_not_written"));
  assert.equal(s.autonomy.haltedBy, "ledger");
});

test("a request is handled once", async () => {
  const s = await setup("shadow"), once = ask();
  await s.engine.handle(once);
  await assert.rejects(s.engine.handle(once), code("request_already_handled"));
  await assert.rejects(s.engine.handle({ ...once, target: "worker-b" }), code("request_id_reused"));
});

test("the controller of pull request 90 must be ready", async () => {
  const at = Date.parse(contracts.health_ready.at);
  assert.equal(controllerMode(contracts.health_ready, at, MINUTE), "ready");
  assert.equal(controllerMode(contracts.health_halted, at, MINUTE), "read_only");
  assert.equal(controllerMode(contracts.health_ready, at + HOUR, MINUTE), "stopped");
  assert.equal(controllerMode({ mode: "ready" }, at, MINUTE), "stopped");
  const s = await setup("enabled", { controller: () => controllerMode(contracts.health_halted, at, MINUTE) });
  assert.equal((await s.engine.handle(ask())).reason, "controller_not_ready");
});

const quiet: CaseSpec = { id: "m", category: "m", seed: 1, traffic: 9_000, sample: 1, faults: [] };
function monitor(spec: CaseSpec, change: { cost?: string | null; calls?: number; scope?: () => Scope } = {}) {
  let world = new World(spec), shift = 0;
  const autonomy = new Autonomy(RUNBOOK_DIGEST, SCOPE, new Decisions());
  const guard = new BudgetGuard({ project: "demo-gefi", limit: money("1", "USD"), maxCalls: change.calls ?? 10_000, approval: "a", expiresAt: NOW + 30 * DAY });
  const ports = new Proxy({} as World, { get: (_, name) => { const value = Reflect.get(world, name) as unknown; return typeof value === "function" ? (value as (...a: unknown[]) => unknown).bind(world) : value; } });
  const parts = {
    scope: change.scope ?? (() => scope()), specs: world.specs(), ports, clock: { now: () => world.clock.now(), sleep: (ms: number) => world.clock.sleep(ms) }, autonomy, budget: guard,
    roundCost: change.cost === null ? null : money(change.cost ?? "0.001", "USD"), limits: { calls: 40, bytes: 1e8, milliseconds: 30_000 }, regions: new Set(["us"]),
    register: new CaseRegister(), intervalMs: 5 * MINUTE, blindRoundsBeforeHalt: 2,
  };
  return { monitor: new Monitor(parts), autonomy, later: (ms: number) => { shift += ms; world = new World(spec, undefined, shift); }, calls: () => world.calls };
}

test("monitoring runs on its interval and joins repeats to one case", async () => {
  const m = monitor({ ...quiet, faults: [{ kind: "release", ref: "worker-c", ago: 60, share: 3_000 }] });
  const first = await m.monitor.round();
  assert.ok(first.state === "done" && first.outcomes[0]!.outcome === "new");
  assert.deepEqual(await m.monitor.round(), { state: "skipped", reason: "too_early" });
  m.later(5 * MINUTE);
  const second = await m.monitor.round();
  assert.ok(second.state === "done" && second.outcomes[0]!.outcome === "repeated");
});

test("a blind monitor halts instead of reporting calm", async () => {
  const m = monitor({ ...quiet, missing: ["probe"] });
  const first = await m.monitor.round();
  assert.ok(first.state === "done" && first.blind);
  m.later(5 * MINUTE);
  await m.monitor.round();
  assert.equal(m.autonomy.haltedBy, "missing_signals");
  m.later(5 * MINUTE);
  assert.deepEqual(await m.monitor.round(), { state: "skipped", reason: "halted_missing_signals" });
});

test("monitoring stops at its cost ceiling, and when its scope is withdrawn", async () => {
  const unknown = monitor(quiet, { cost: null });
  assert.deepEqual(await unknown.monitor.round(), { state: "skipped", reason: "budget_unknown_cost" });
  assert.deepEqual([unknown.calls(), unknown.autonomy.haltedBy], [0, "cost"]);
  const few = monitor(quiet, { calls: 39 });
  assert.deepEqual(await few.monitor.round(), { state: "skipped", reason: "budget_calls_exhausted" });
  const gone = monitor(quiet, { scope: () => scope({ revoked: true }) });
  assert.deepEqual(await gone.monitor.round(), { state: "skipped", reason: "profile_revoked" });
  assert.equal(gone.autonomy.haltedBy, "scope_changed");
});

test("shadow agreement counts an undecided case against the agent", () => {
  assert.deepEqual(shadowAgreement([{ wouldRun: true, reviewer: true }, { wouldRun: true, reviewer: false }, { wouldRun: false, reviewer: false }, { wouldRun: true, reviewer: null }]), { agreementBps: 5_000, falseActions: 1, undecided: 1 });
  assert.equal(shadowAgreement([]).agreementBps, 0);
});

test("a halt that comes while a decision is checked stays", async () => {
  const s = await setup("propose");
  const slow = new Autonomy(RUNBOOK_DIGEST, SCOPE, { consume: () => { slow.halt("cost", NOW); return Promise.resolve(true); }, stands: () => Promise.resolve(true) });
  await assert.rejects(slow.change(decide("propose"), NOW), code("mode_changed"));
  assert.deepEqual([slow.mode, slow.haltedBy, s.autonomy.mode], ["halted", "cost", "propose"]);
});

test("the same worker with an older fence has lost its lease", async () => {
  const store = new Store();
  const old = (await acquire(store, "k", "w1", NOW, 10 * MINUTE))!;
  store.held.set("k", { ...old, fence: old.fence + 1 });
  assert.equal(await holds(store, old, NOW + 1), false);
});

test("the daily limit holds after every cooldown", async () => {
  const s = await setup("shadow"), reasons: string[] = [];
  for (let i = 0; i < 5; i += 1) { reasons.push((await s.engine.handle(ask())).reason); s.clock.add(HOUR); }
  assert.deepEqual(reasons, [...Array<string>(4).fill("shadow_has_no_effect"), "daily_limit"]);
});

test("two rounds never overlap", async () => {
  const m = monitor(quiet);
  const first = m.monitor.round();
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(await m.monitor.round(), { state: "skipped", reason: "round_in_progress" });
  assert.equal((await first).state, "done");
});

/** The points that session B found in its review of wave 5. */
test("false actions and values that are not numbers keep the gate shut", () => {
  const window = PRETEND.windows[0]!;
  assert.deepEqual(gateProblems(PRETEND), []);
  assert.deepEqual(gateProblems({ ...PRETEND, windows: [window, { ...window, id: "b", falseActions: 1 }] }), ["false_action"]);
  for (const name of ["cases", "verifiedBps", "outOfScope", "falseActions"] as const) for (const value of [NaN, Infinity, -1]) {
    assert.ok(gateProblems({ ...PRETEND, windows: [window, { ...window, id: "b", [name]: value }] }).includes("evidence_malformed"), `${name} ${value}`);
  }
  assert.ok(gateProblems({ ...PRETEND, haltRecoveryBps: NaN }).includes("evidence_malformed"));
  assert.ok(gateProblems({ ...PRETEND, haltRecoveryBps: 10_001 }).includes("evidence_malformed"));
});

test("nothing runs before its start is written", async () => {
  const s = await setup("enabled", { receipts: { ...kept([]), write: () => Promise.reject(new Error("disk")) } });
  await assert.rejects(s.engine.handle(ask()), code("receipt_not_written"));
  assert.deepEqual([s.runs.length, s.autonomy.haltedBy], [0, "ledger"]);
  const ok = await setup("enabled");
  await ok.engine.handle(ask());
  assert.deepEqual(ok.written.map((r) => r.result), ["started", "succeeded"]);
  const blind = await setup("enabled", { receipts: { ...kept([]), past: () => Promise.reject(new Error("disk")) } });
  assert.deepEqual(result(await blind.engine.handle(ask())), ["refused", "receipts_unreadable"]);
  assert.deepEqual([blind.runs.length, blind.autonomy.haltedBy], [0, "ledger"]);
});

test("the limits hold for a new engine as well", async () => {
  const s = await setup("enabled"), once = ask();
  await s.engine.handle(once);
  const next = (): Engine => new Engine({ ...s.parts, budget: new BudgetGuard({ project: "demo-gefi", limit: money("1", "USD"), maxCalls: 99, approval: "a", expiresAt: NOW + 30 * DAY }) });
  assert.equal((await next().handle(ask())).reason, "cooldown");
  await assert.rejects(next().handle(once), code("request_already_handled"));
  await assert.rejects(next().handle({ ...once, target: "worker-b" }), code("request_id_reused"));
  for (let i = 0; i < 3; i += 1) { s.clock.add(HOUR); assert.equal((await next().handle(ask())).result, "succeeded"); }
  s.clock.add(HOUR);
  assert.equal((await next().handle(ask())).reason, "daily_limit");
  const bad = await setup("enabled", { effects: { preconditions: (id) => Promise.resolve(new Set(runbook(id).preconditions)), run: () => Promise.resolve("failed") } });
  await bad.engine.handle(ask());
  bad.clock.add(HOUR);
  await new Engine(bad.parts).handle(ask());
  assert.equal(bad.autonomy.haltedBy, "repeated_failure");
});

test("a run without an end stops the next one also days later, from the store on disk", async () => {
  const store = new MonitorStore(":memory:", OWNER), s = await setup("enabled", { receipts: store });
  const dying: ReceiptPort = { past: (...of) => store.past(...of), write: (r) => (r.result === "started" ? store.write(r) : Promise.reject(new Error("killed"))) };
  await new Engine({ ...s.parts, receipts: dying }).handle(ask()).catch(() => undefined);
  // One long decision, made before the start, and nobody has looked at the crash.
  const autonomy = new Autonomy(RUNBOOK_DIGEST, SCOPE, new Decisions());
  for (const step of ["propose", "shadow", "enabled"] as const) await autonomy.change(decide(step, NOW, { expiresAt: NOW + 9 * DAY }), NOW, PRETEND);
  const later = await setup("enabled", { receipts: store, autonomy });
  later.clock.add(3 * DAY);
  assert.equal((await later.engine.handle(ask())).reason, "previous_run_unfinished");
  assert.deepEqual([autonomy.haltedBy, later.runs], ["internal", []]);
});

test("a run that never ended stops the next one until a person decides again", async () => {
  const s = await setup("enabled");
  await s.engine.handle(ask());
  s.written.pop();
  s.clock.add(2 * HOUR);
  assert.deepEqual(result(await new Engine(s.parts).handle(ask())), ["refused", "previous_run_unfinished"]);
  assert.deepEqual([s.runs.length, s.autonomy.haltedBy], [1, "internal"]);
  const now = NOW + 2 * HOUR;
  for (const step of ["observe", "propose", "shadow", "enabled"] as const) await s.autonomy.change(decide(step, now + 1), now + 1, PRETEND);
  assert.equal((await new Engine(s.parts).handle(ask({ expiresAt: now + DAY }))).result, "succeeded");
});

test("a request that runs out during the checks does not run", async () => {
  for (const mode of ["shadow", "enabled"] as const) {
    const s: Awaited<ReturnType<typeof setup>> = await setup(mode, { effects: { preconditions: (id) => { s.clock.add(10 * MINUTE); return Promise.resolve(new Set(runbook(id).preconditions)); }, run: () => { throw new Error("must not run"); } } });
    assert.deepEqual(result(await s.engine.handle(ask({ expiresAt: NOW + 5 * MINUTE }))), ["refused", "request_expired"]);
  }
  const slow = await setup("enabled"), port = kept(slow.written);
  const engine = new Engine({ ...slow.parts, receipts: { ...port, write: (r) => { if (r.result === "started") slow.clock.add(10 * MINUTE); return port.write(r); } } });
  assert.deepEqual(result(await engine.handle(ask({ expiresAt: NOW + 5 * MINUTE }))), ["refused", "request_expired"]);
  assert.equal(slow.runs.length, 0);
});

test("the history of another target or runbook does not count", async () => {
  const s = await setup("enabled");
  await s.engine.handle(ask());
  // A store may return more than it was asked for.
  const engine = new Engine({ ...s.parts, receipts: { ...s.parts.receipts, past: () => Promise.resolve(s.written) } });
  assert.equal((await engine.handle(ask({ target: "worker-b" }))).result, "succeeded");
  const old = s.written.map((r) => ({ ...r, id: `old-${r.id}`, at: r.at - 2 * DAY }));
  const late = await setup("enabled");
  late.written.push(...old.filter((r) => r.result === "started"));
  assert.equal((await new Engine({ ...late.parts, receipts: { ...late.parts.receipts, past: () => Promise.resolve(late.written) } }).handle(ask())).result, "succeeded");
});

test("failures count only in a row, and only real trouble calls a person", async () => {
  const outcomes = ["failed", "succeeded", "failed"] as const;
  let turn = 0;
  const s = await setup("enabled", { effects: { preconditions: (id) => Promise.resolve(new Set(runbook(id).preconditions)), run: () => Promise.resolve(outcomes[turn++]!) } });
  const seen: boolean[] = [];
  for (const _ of outcomes) { seen.push((await s.engine.handle(ask())).escalate); s.clock.add(HOUR); }
  assert.deepEqual([seen, s.autonomy.mode], [[true, false, true], "enabled"]);
  const denied = await setup("observe");
  assert.equal((await denied.engine.handle(ask())).escalate, false);
  const unsure = await setup("enabled", { verifier: { principal: "reader-b", confirm: () => Promise.resolve(null) } });
  assert.deepEqual([(await unsure.engine.handle(ask())).escalate, unsure.autonomy.mode], [true, "enabled"]);
});

test("a revoked profile and used-up calls stop the engine", async () => {
  let revoked = false;
  const s = await setup("enabled", { scope: () => scope({ revoked }) });
  revoked = true;
  assert.deepEqual([result(await s.engine.handle(ask())), s.autonomy.haltedBy], [["refused", "scope_changed"], "scope_changed"]);
  let calls = 0;
  const later = await setup("enabled", { scope: () => scope({ revoked: (calls += 1) > 2 }) });
  assert.deepEqual([result(await later.engine.handle(ask())), later.runs.length], [["refused", "scope_changed"], 0]);
  const guard = (change: object): BudgetGuard => new BudgetGuard({ project: "demo-gefi", limit: money("1", "USD"), maxCalls: 9, approval: "a", expiresAt: NOW + DAY, ...change });
  const spent = await setup("enabled", { budget: guard({ maxCalls: 0 }) });
  assert.deepEqual([(await spent.engine.handle(ask())).reason, spent.autonomy.haltedBy], ["budget_calls_exhausted", "cost"]);
  const closed = guard({});
  closed.shutDown("x");
  const down = await setup("enabled", { budget: closed });
  assert.deepEqual([(await down.engine.handle(ask())).reason, down.autonomy.haltedBy], ["budget_shut_down", "cost"]);
  const none = await setup("enabled", { budget: guard({ approval: null }) });
  assert.deepEqual([(await none.engine.handle(ask())).reason, none.autonomy.mode], ["budget_no_approval", "enabled"]);
});

test("a halt for repeated failure needs failures of one runbook at one target", async () => {
  const s = await setup("enabled", { effects: { preconditions: (id) => Promise.resolve(new Set(runbook(id).preconditions)), run: () => Promise.resolve("failed") } });
  const engine = new Engine({ ...s.parts, receipts: { ...s.parts.receipts, past: () => Promise.resolve(s.written) } });
  await engine.handle(ask());
  await engine.handle(ask({ target: "worker-b" }));
  assert.equal(s.autonomy.mode, "enabled");
  for (const wanted of ["enabled", "enabled", "halted"]) {
    s.clock.add(HOUR);
    await engine.handle(ask({ runbook: "group_alerts" }));
    assert.equal(s.autonomy.mode, wanted);
  }
});
