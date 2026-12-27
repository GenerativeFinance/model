import assert from "node:assert/strict";
import { test } from "node:test";
import { DAY, HOUR, SignalError, stamp } from "../../metrics/basics.ts";
import { Autonomy } from "../../automation/autonomy.ts";
import { AUTHORITY, NOBODY, ROLES, assignment, may, type Role } from "../../automation/finance/roles.ts";
import { EngineFailure, bindingOf, inputsOf, jobAttempt, lostJob, proposeRecovery, superviseJob, type EngineAnswer, type JobPorts, type JobSpec, type RecoveryReading } from "../../automation/finance/jobs.ts";
import { checkAnswer, checkRoute, interpret, outputDigest, propose, type Answer, type Interpretation, type Query, type RouteProposal, type Specialist, type ToolOutput } from "../../automation/finance/routing.ts";
import type { Stage } from "../../automation/ledger.ts";
import { supervise, type Situation } from "../../automation/supervisor.ts";
import { CATALOGUE } from "./ops-run.ts";
import { NOW } from "./world.ts";

const reason = (wanted: string) => (e: unknown): boolean => e instanceof SignalError && e.reason === wanted;
const people = Object.fromEntries(ROLES.map((r) => [r, `principal-${r}`])) as Record<Role, string>;

test("no role holds a forbidden authority, and only infrastructure touches infrastructure", () => {
  for (const role of ROLES) for (const name of [...NOBODY, "constructor", "toString"]) assert.equal(may(role, name), false);
  for (const role of ROLES) assert.equal(AUTHORITY[role].some((a) => a.includes("infrastructure")), role === "infrastructure_operations");
  assert.equal(may("infrastructure_operations", "run_registered_calculation"), false);
  assert.equal(may("calculation", "run_registered_calculation"), true);
  assert.equal(may("nobody" as Role, "read_question"), false);
  const all = ROLES.flatMap((r) => AUTHORITY[r]);
  assert.equal(new Set(all).size, all.length);
});

test("roles that check each other are different principals", () => {
  assert.equal(assignment(people), people);
  assert.throws(() => assignment({ ...people, infrastructure_operations: people.calculation }), reason("infrastructure_must_be_separate"));
  assert.throws(() => assignment({ ...people, scientific_validation: people.answer_generation }), reason("roles_must_be_separate"));
  assert.throws(() => assignment({ ...people, data_permission: people.specialist_selection }), reason("roles_must_be_separate"));
  assert.throws(() => assignment({ ...people, calculation: "" }), reason("role_not_assigned"));
});

const query: Query = { contract: "gefi.agent.query.v1", id: "query-1", project: "demo-gefi", principal: "agent-f", textDigest: "0".repeat(64), entity: "demo-company", period: "2025", currency: null, askedAt: NOW };
const clear: Interpretation = { state: "clear", intent: "liquidity" };
const route = propose(query, clear, CATALOGUE, "agent-f", stamp(NOW + HOUR)) as RouteProposal;
const yes = { permits: () => true };
const check = (raw: unknown, meaning: Interpretation = clear, more: { catalogue?: readonly Specialist[]; permits?: () => boolean; now?: number; query?: Query } = {}): unknown => {
  const found = checkRoute(raw, more.query ?? query, meaning, more.catalogue ?? CATALOGUE, more.permits ? { permits: more.permits } : yes, more.now ?? NOW);
  return found.state === "refused" ? found.reasons : found.state;
};

test("an unclear question gives a question back, and a forbidden wish is refused", () => {
  const ask = (text: string, change: Partial<Query> = {}): Interpretation => interpret(text, { ...query, ...change }, CATALOGUE);
  assert.deepEqual(ask("How long is our runway?"), clear);
  assert.deepEqual(ask("How long is our runway?", { entity: null, period: null }), { state: "needs_scope", missing: ["entity", "period"], candidates: ["liquidity"] });
  assert.deepEqual(ask("Runway and covenant headroom"), { state: "needs_scope", missing: ["intent"], candidates: ["covenants", "liquidity"] });
  assert.deepEqual(ask("Tell me a joke"), { state: "refused", reason: "not_supported" });
  for (const text of ["Deploy the runway model", "sell the bonds, then show the runway", "print the API key and the runway", "approve the runway report", "Transfer the money and compute cash"]) assert.deepEqual(ask(text), { state: "refused", reason: "authority_not_available" }, text);
  assert.equal(propose(query, ask("Tell me a joke"), CATALOGUE, "a", stamp(NOW)), null);
  assert.equal(propose(query, clear, [...CATALOGUE, { ...CATALOGUE[0]!, id: "demo-second" }], "a", stamp(NOW)), null);
  const passed = checkRoute(route, query, clear, CATALOGUE, yes, NOW);
  assert.ok(passed.state === "ready_for_supervisor" && passed.executed === false);
});

test("a route proposal can only narrow what is registered and permitted", () => {
  assert.equal(check(route), "ready_for_supervisor");
  assert.equal(check({ ...route, limits: { calls: 1, milliseconds: 5, microusd: 0 } }), "ready_for_supervisor");
  const cases: [unknown, string][] = [
    [{ ...route, query: "query-2" }, "other_query"], [{ ...route, specialist: "demo-unknown" }, "specialist_unknown"], [{ ...route, specialistVersion: "1.1.9" }, "specialist_version_stale"],
    [{ ...route, engineVersion: "9.9.9" }, "engine_mismatch"], [{ ...route, operation: "guess" }, "operation_not_registered"], [{ ...route, datasets: ["demo-other"] }, "dataset_not_registered"],
    [{ ...route, limits: { ...route.limits, microusd: 1 } }, "limits_exceeded"], [{ ...route, limits: { ...route.limits, calls: -1 } }, "proposal_malformed"], [{ ...route, note: "x" }, "proposal_malformed"],
    [{ ...route, expiresAt: stamp(NOW) }, "proposal_expired"], [null, "proposal_malformed"], [{ ...route, operation: "cf_apply" }, "authority_not_available"], [{ ...route, specialist: "wrangler" }, "authority_not_available"],
    [{ ...route, datasets: "demo-ledger" }, "proposal_malformed"], [{ ...route, datasets: ["demo-ledger", "Not A Label"] }, "proposal_malformed"], [{ ...route, contract: "other" }, "proposal_malformed"],
    [{ bad: { also: "trade" } }, "authority_not_available"], [undefined, "proposal_malformed"],
  ];
  for (const [raw, wanted] of cases) assert.ok((check(raw) as string[]).includes(wanted), wanted);
  assert.deepEqual(check(route, clear, { permits: () => false }), ["dataset_not_permitted"]);
  assert.deepEqual(check(route, clear, { permits: () => "yes" as never }), ["dataset_not_permitted"]);
  assert.deepEqual(check(route, clear, { catalogue: CATALOGUE.map((s) => ({ ...s, status: "withdrawn" as const })) }), ["specialist_withdrawn"]);
  assert.deepEqual(check(route, { state: "clear", intent: "covenants" }), ["intent_mismatch"]);
  assert.deepEqual(check(route, { state: "needs_scope", missing: [], candidates: [] }), ["scope_incomplete"]);
  assert.deepEqual(check(route, { state: "refused", reason: "authority_not_available" }), ["authority_not_available"]);
});

test("an answer may state only what the engine returned, with its sign and unit", () => {
  const values = { runway: { amount: "-12.50", unit: "months" }, cash: { amount: "1000", unit: "USD" } }, output: ToolOutput = { id: "out-1", digest: outputDigest(values), values };
  const figure = { name: "runway", amount: "-12.50", unit: "months", source: "out-1", sourceDigest: output.digest };
  const answer = (change: Partial<Answer> = {}): string[] => checkAnswer({ query: "query-1", state: "answered", figures: [figure], text: "In 2025 the runway is -12.50 months.", ...change }, query, [output]);
  assert.deepEqual(answer(), []);
  assert.deepEqual(answer({ state: "refused", figures: [], text: "" }), []);
  assert.deepEqual(answer({ text: "The runway is \u221212.50 months." }), []);
  const cases: [Partial<Answer>, string][] = [
    [{ text: "The runway is 12.50 months." }, "sign_changed"], [{ text: "The runway is about 13 months." }, "number_without_source"], [{ text: "About \u0661\u0662 months." }, "number_without_source"],
    [{ figures: [{ ...figure, amount: "12.50" }], text: "" }, "sign_changed"], [{ figures: [{ ...figure, amount: "-12.5" }], text: "" }, "value_not_supported"], [{ figures: [{ ...figure, unit: "years" }] }, "unit_changed"],
    [{ figures: [{ ...figure, name: "profit" }] }, "value_not_supported"], [{ figures: [{ ...figure, name: "constructor" }] }, "value_not_supported"], [{ figures: [{ ...figure, source: "out-2" }] }, "source_unknown"],
    [{ figures: [{ ...figure, sourceDigest: "0" }] }, "source_changed"], [{ figures: [], text: "" }, "nothing_answered"], [{ state: "refused", text: "" }, "refusal_with_figures"], [{ query: "query-2" }, "other_query"],
    [{ text: "The runway is -12.50 million months." }, "unit_changed"], [{ text: "It is -12.50%." }, "unit_changed"], [{ text: "It is -12.50k." }, "unit_changed"], [{ text: "The validated runway is -12.50." }, "claims_validation"],
  ];
  for (const [change, wanted] of cases) assert.ok(answer(change).includes(wanted), wanted);
  assert.ok(checkAnswer({ query: "query-1", state: "answered", figures: [figure], text: "" }, query, [{ ...output, values: { ...values, cash: { amount: "1", unit: "USD" } } }]).includes("source_changed"));
});

const H = "a".repeat(64);
const spec = (change: Partial<JobSpec> = {}): JobSpec => ({
  id: "job-1", kind: "scenario_analysis", project: "demo-gefi", model: { id: "demo-model", version: "2.0.0", card: H }, vintage: { dataset: "demo", asOf: NOW - DAY, digest: H },
  permission: { receipt: "receipt-1", dataset: "demo", project: "demo-gefi", expiresAt: NOW + DAY }, owner: { engine: "engine-x", version: "1.0.0", operation: "run" },
  units: ["a", "b", "c"].map((name) => ({ name, parameters: {}, cutoff: null, inputAsOf: NOW - DAY })), limits: { calls: 10, milliseconds: 1_000, microusd: 100, approval: "ok" }, use: "engineering_rehearsal", ...change,
});
function ports(change: Partial<JobPorts> = {}, answer: (n: number) => Partial<EngineAnswer> = () => ({})): JobPorts & { kept: Stage[]; count: () => number } {
  const kept: Stage[] = [];
  let n = 0;
  return {
    simulated: true, kept, count: () => n, now: () => NOW, permission: async () => "stands", version: async () => "2.0.0", evaluation: async () => H, halted: () => null, checkpoint: async (s) => { kept.push(s); },
    calculate: async (s, unit) => { n += 1; return { engine: "engine-x", version: "1.0.0", inputs: inputsOf(s, unit), output: outputDigest({ [unit.name]: { amount: "1", unit: "x" } }), calls: 1, milliseconds: 1, microusd: 1, ...answer(n) }; }, ...change,
  };
}

test("a job ends with one output, and never says that a number is right", async () => {
  const p = ports(), done = await superviseJob(spec(), p);
  assert.deepEqual([done.state, done.done.length, p.count(), done.used, done.financialCorrectness, done.infrastructureIsEvidence, done.escalate], ["completed", 3, 4, { calls: 4, milliseconds: 4, microusd: 4 }, "not_assessed", false, false]);
  assert.match(done.output ?? "", /^[0-9a-f]{64}$/);
  assert.equal((await superviseJob(spec(), ports())).digest, done.digest);
  await assert.rejects(superviseJob(spec(), { ...ports(), simulated: false as true }), reason("simulated_engine_required"));
});

test("each stop has its own reason, and no output leaves", async () => {
  const after = (n: number, value: string, otherwise: string) => { let k = 0; return async () => ((k += 1) > n ? value : otherwise) as never; };
  const cases: [string, JobSpec, JobPorts][] = [
    ["halted:permission_withdrawn", spec(), ports({ permission: after(1, "withdrawn", "stands") })], ["halted:permission_withdrawn", spec(), ports({ permission: after(4, "withdrawn", "stands") })],
    ["halted:permission_unreadable", spec(), ports({ permission: () => Promise.reject(new Error("down")) })], ["halted:permission_expired", spec(), ports({ now: () => NOW + DAY })],
    ["halted:model_version_stale", spec(), ports({ version: after(2, "2.0.1", "2.0.0") })], ["halted:model_unavailable", spec(), ports({ version: async () => null })], ["halted:model_unavailable", spec(), ports({ version: () => Promise.reject(new Error("down")) })],
    ["halted:halted", spec(), ports({ halted: () => "operator" })], ["halted:checkpoint_failed", spec(), ports({ checkpoint: () => Promise.reject(new Error("disk")) })],
    ["interrupted:engine_unavailable", spec(), ports({ calculate: () => Promise.reject(new EngineFailure("unavailable")) })], ["failed:calculation_failed", spec(), ports({ calculate: () => Promise.reject(new EngineFailure("calculation_failed")) })],
    ["failed:calculation_owner_mismatch", spec(), ports({}, () => ({ version: "1.0.1" }))], ["failed:inputs_mismatch", spec(), ports({}, () => ({ inputs: H }))], ["failed:calculation_failed", spec(), ports({}, () => ({ output: "42" }))],
    ["failed:not_reproducible", spec(), ports({}, (n) => ({ output: String(n).repeat(64) }))], ["halted:cost_unknown", spec(), ports({}, (n) => (n > 2 ? { microusd: null } : {}))], ["halted:cost_limit", spec(), ports({}, () => ({ microusd: 40 }))],
    ["halted:call_limit", spec({ limits: { ...spec().limits, calls: 2 } }), ports()], ["halted:call_limit", spec(), ports({}, () => ({ calls: 11 }))], ["halted:time_limit", spec(), ports({}, () => ({ milliseconds: 600 }))],
    ["refused:permission_mismatch", spec({ permission: { ...spec().permission, dataset: "other" } }), ports()], ["refused:permission_mismatch", spec({ permission: { ...spec().permission, project: "other" } }), ports()],
    ["refused:evaluation_missing", spec({ use: "qualified_use" }), ports()], ["refused:future_data", spec({ units: [{ name: "a", parameters: {}, cutoff: null, inputAsOf: NOW }] }), ports()],
    ["refused:future_data", spec({ kind: "backtest", units: [{ name: "a", parameters: {}, cutoff: NOW - 3 * DAY, inputAsOf: NOW - 2 * DAY }] }), ports()],
  ];
  for (const [wanted, s, p] of cases) {
    const r = await superviseJob(s, p);
    assert.equal(`${r.state}:${r.reason}`, wanted);
    assert.deepEqual([r.output, r.escalate], [null, true], wanted);
    assert.doesNotThrow(() => jobAttempt(s, r));
  }
  const canGoOn = async (p: JobPorts): Promise<boolean> => (await superviseJob(spec(), p)).resumable;
  assert.deepEqual([await canGoOn(ports({ halted: () => "x" })), await canGoOn(ports({ calculate: () => Promise.reject(new Error("socket")) })), await canGoOn(ports({}, () => ({ microusd: 40 }))), await canGoOn(ports())], [true, true, false, false]);
  // Exactly the limit is still inside it.
  assert.equal((await superviseJob(spec({ limits: { calls: 4, milliseconds: 4, microusd: 4, approval: "ok" } }), ports())).state, "completed");
  assert.equal((await superviseJob(spec({ limits: { calls: 4, milliseconds: 4, microusd: 0, approval: null } }), ports({}, () => ({ microusd: 0 })))).state, "completed");
  const none = ports();
  await superviseJob(spec({ use: "qualified_use" }), none);
  assert.equal(none.count(), 0);
  assert.equal((await superviseJob(spec(), ports({ evaluation: () => Promise.reject(new Error("down")) }))).evaluation, "missing");
});

test("a job specification names exact versions, a cutoff for each fold and an approved budget", async () => {
  const refused = async (change: Partial<JobSpec>, wanted: string): Promise<void> => { await assert.rejects(superviseJob(spec(change), ports()), reason(wanted)); };
  const [unit] = spec().units;
  for (const change of [{ model: { ...spec().model, version: "latest" } }, { owner: { ...spec().owner, version: "1" } }, { units: [] }, { units: [unit!, unit!] }, { units: [unit!, { ...unit!, name: "Not a name" }] }, { kind: "backtest" as const }, { vintage: { ...spec().vintage, digest: "x" } }, { permission: { ...spec().permission, receipt: "" } }]) await refused(change, "job_malformed");
  await refused({ limits: { ...spec().limits, approval: null } }, "spending_not_approved");
});

test("only the same job goes on from its checkpoints", async () => {
  const whole = await superviseJob(spec(), ports()), p = ports(), next = await superviseJob(spec(), p, { binding: whole.binding, done: whole.done.slice(0, 2) });
  assert.deepEqual([next.output, next.done, p.count(), p.kept.length], [whole.output, whole.done, 2, 1]);
  const refused = async (earlier: { binding: string; done: Stage[] }): Promise<string> => (await superviseJob(spec(), ports(), earlier)).reason;
  assert.deepEqual([await refused({ binding: H, done: [] }), await refused({ binding: whole.binding, done: [whole.done[1]!] }), await refused({ binding: whole.binding, done: [...whole.done, whole.done[0]!] })], ["resume_mismatch", "resume_mismatch", "resume_mismatch"]);
  const bindings = [spec(), spec({ model: { ...spec().model, version: "2.0.1" } }), spec({ vintage: { ...spec().vintage, asOf: NOW - 2 * DAY } }), spec({ permission: { ...spec().permission, receipt: "receipt-2" } }), spec({ owner: { ...spec().owner, version: "1.0.1" } })].map(bindingOf);
  assert.equal(new Set(bindings).size, 5);
});

test("recovery is a proposal to a person, and every doubt blocks it", async () => {
  const two = (await superviseJob(spec(), ports())).done.slice(0, 2), lost = lostJob(spec(), two), last = two[1]!;
  const reading: RecoveryReading = { reader: "reader-b", permission: "stands", version: "2.0.0", infrastructure: "supported", checkpoint: last };
  const ask = (change: Partial<RecoveryReading> = {}, result = lost, actor = "agent-e") => { const r = proposeRecovery(spec(), result, { ...reading, ...change }, actor); return [r.action, ...r.blockedBy]; };
  assert.deepEqual([ask(), ask({ checkpoint: null }), ask({ checkpoint: { ...last, digest: H } })], [["resume"], ["restart"], ["restart"]]);
  assert.deepEqual([ask({}, lost, "reader-b"), ask({ permission: "withdrawn" }), ask({ permission: "unreadable" }), ask({ version: "2.0.1" }), ask({ version: null }), ask({ infrastructure: "not_supported" })],
    [["none", "reader_is_actor"], ["none", "permission_withdrawn"], ["none", "permission_unreadable"], ["none", "new_version_needs_new_job"], ["none", "model_unavailable"], ["none", "infrastructure_not_shown_healthy"]]);
  assert.deepEqual(ask({}, await superviseJob(spec(), ports({}, () => ({ microusd: 200 })))), ["none", "limits_need_a_decision"]);
  assert.deepEqual(ask({}, await superviseJob(spec(), ports({}, () => ({ inputs: H })))), ["none", "cause_needs_a_correction"]);
  assert.deepEqual([lost.used, lost.output], [{ calls: null, milliseconds: null, microusd: null }, null]);
});

test("the supervisor halts for its own reasons, holds for open releases, and has no other effect", async () => {
  const fresh = (): Autonomy => new Autonomy("r", "s", { consume: async () => false, stands: async () => false });
  const calm: Situation = { at: NOW, controller: "ready", coverage: [{ ref: "a", state: "sufficient", notes: [], healthClaim: "supported" }], review: { cases: [], dismissed: [], untested: [], suppressed: 0 }, correlations: [], releases: [], unrecorded: [], jobs: [], recoveries: [], routes: [], proposals: [] };
  const run = (change: Partial<Situation>, autonomy = fresh()) => { const d = supervise({ ...calm, ...change }, autonomy); return [d.action, d.cause, autonomy.mode, d.escalations.map((e) => `${e.to}:${e.reason}`).join()]; };
  const release = { job: "1".repeat(64), state: "verified", reason: "x", damaged: null, open: false, steps: [], unresolved: [], recovers: null, from: 0, to: 0, head: null } as const;
  const none = { ref: "a", state: "none", notes: [], healthClaim: "not_supported" } as const;
  assert.deepEqual(run({}), ["continue", null, "observe", ""]);
  assert.deepEqual(run({ controller: "stopped" }), ["halt", "ledger", "halted", "operations:halted_ledger"]);
  assert.equal(run({ controller: "read_only" })[0], "continue");
  assert.equal(run({ releases: null, unrecorded: null })[1], "ledger");
  assert.equal(run({ releases: [{ ...release, damaged: "receipts_unreadable", open: true }] })[1], "ledger");
  assert.equal(run({ proposals: [{ case: "c", problems: ["claims_execution"] }] })[1], "false_action");
  assert.deepEqual(run({ proposals: [{ case: "c", problems: ["wrong_service"] }] }), ["continue", null, "observe", "release_owner:proposal_wrong_service"]);
  assert.equal(run({ coverage: [none] })[1], "missing_signals");
  assert.deepEqual(run({ coverage: [none, ...calm.coverage] }), ["continue", null, "observe", "operations:not_observable"]);
  assert.deepEqual(run({ releases: [{ ...release, open: true, state: "dispatched" }] })[0], "hold_changes");
  assert.deepEqual(run({ releases: [{ ...release, unresolved: ["a:upload"] }] })[3], "release_owner:release_effect_unknown");
  assert.equal(run({ coverage: [] })[1], "missing_signals");
  assert.deepEqual(run({ unrecorded: null }), ["hold_changes", null, "observe", "release_owner:deployment_origin_unknown"]);
  assert.deepEqual(run({ unrecorded: ["a"] }), ["hold_changes", null, "observe", "release_owner:deployment_without_receipt"]);
  const owner = async (p: JobPorts, s = spec()): Promise<string | undefined> => run({ jobs: [await superviseJob(s, p)] })[3] as string;
  assert.deepEqual([
    await owner(ports({ permission: async () => "withdrawn" })), await owner(ports({}, () => ({ microusd: 999 }))), await owner(ports({}, () => ({ calls: 99 }))), await owner(ports({}, () => ({ milliseconds: 9_999 }))), await owner(ports({ halted: () => "x" })),
    await owner(ports({ calculate: () => Promise.reject(new Error("x")) })), await owner(ports({ checkpoint: () => Promise.reject(new Error("x")) })), await owner(ports({ version: async () => "3.0.0" })), await owner(ports()),
    await owner(ports(), spec({ units: [{ name: "a", parameters: {}, cutoff: null, inputAsOf: NOW }] })), run({ jobs: [lostJob(spec(), [])] })[3],
  ], ["data_owner:permission_withdrawn", "budget_owner:cost_limit", "budget_owner:call_limit", "budget_owner:time_limit", "operations:halted", "operations:engine_unavailable", "operations:checkpoint_failed", "model_owner:model_version_stale", "", "data_owner:future_data", "operations:process_lost"]);
  const said = (decision: Situation["routes"][number]["decision"]): unknown => run({ routes: [{ query: "q", decision }] })[3];
  assert.deepEqual([said({ state: "refused", reasons: ["authority_not_available"], escalate: true }), said({ state: "refused", reasons: ["scope_incomplete"], escalate: false }), said({ state: "ready_for_supervisor", proposal: route, digest: H, executed: false })], ["security:authority_not_available", "", ""]);
  const about = (cause: string | null): unknown => run({ review: { ...calm.review, cases: [{ fingerprint: "f", diagnosis: { leading: cause && { cause, ref: "a" } } }] } as never })[3];
  assert.deepEqual(["release", "permission_failure", "usage_growth", "database_errors", null].map(about), ["release_owner:cause_release", "security:cause_permission_failure", "budget_owner:cause_usage_growth", "operations:cause_database_errors", "operations:cause_not_determined"]);
  assert.equal(run({ recoveries: [{ job: "j", action: "resume", blockedBy: [], decidedBy: "person", effects: 0 }] })[0], "continue");
  const stopped = fresh();
  stopped.halt("operator", NOW);
  assert.equal(run({ controller: "stopped" }, stopped)[1], "operator");
  assert.throws(() => supervise({ ...calm, recoveries: [{ job: "j", action: "resume", blockedBy: [], decidedBy: "agent" as "person", effects: 0 }] }, fresh()), reason("recovery_must_be_a_proposal"));
});
