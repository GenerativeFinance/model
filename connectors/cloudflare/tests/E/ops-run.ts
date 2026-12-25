/** Runs the scenarios of wave 4. `node tests/E/ops-run.ts A` prints the scores of set A as JSON. Everything is invented. */
import { existsSync, readFileSync } from "node:fs";
import { DAY, HOUR, digest, stamp } from "../../metrics/basics.ts";
import { coverageOf, coverageRefused, type Coverage } from "../../metrics/coverage.ts";
import type { Grant, Scope } from "../../metrics/scope.ts";
import { review } from "../../incident/case.ts";
import { correlate, releaseJobs, reviewProposal, unrecordedDeployments, type JobSource, type ReleaseJob } from "../../incident/changes.ts";
import { observe, watchable, type Snapshot } from "../../incident/observe.ts";
import { planRemediation, type RemediationPlan } from "../../incident/remediation.ts";
import { Autonomy } from "../../automation/autonomy.ts";
import { fromRelease, type Attempt, type Stage } from "../../automation/ledger.ts";
import { EngineFailure, bindingOf, inputsOf, jobAttempt, lostJob, proposeRecovery, superviseJob, type JobPorts, type JobResult, type JobSpec, type RecoveryProposal } from "../../automation/finance/jobs.ts";
import { checkRoute, interpret, propose, type Query, type RouteDecision, type Specialist } from "../../automation/finance/routing.ts";
import { supervise, type SupervisorDecision } from "../../automation/supervisor.ts";
import { World as ReleaseWorld } from "../../release/certification/world.ts";
import { Journal, MemoryStore, type Store } from "../../release/journal.ts";
import { LIMIT, REGIONS } from "./evaluate.ts";
import type { Expected, JobScript, ReleaseScript, RouteTrick, Scenario } from "./ops-scenarios.ts";
import { M, NOW, World, declaredOf, scope } from "./world.ts";

const hex = (value: unknown): string => digest({ invented: value });

/** Invented specialists for rehearsals. None of them is a model of GeFi, and none is qualified for anything. */
const specialist = (id: string, intent: string, words: readonly string[], operation: string): Specialist => ({
  id, version: "1.2.0", status: "rehearsal", intent, words, engine: { id: `engine-${intent}`, version: "3.0.1", operations: [operation] }, needs: ["entity", "period"],
  datasets: ["demo-ledger", `demo-${intent}`], limits: { calls: 4, milliseconds: 60_000, microusd: 0 },
});
export const CATALOGUE: readonly Specialist[] = [
  specialist("demo-treasury", "liquidity", ["runway", "liquidity", "cash"], "project_runway"), specialist("demo-credit", "covenants", ["covenant", "covenants", "headroom"], "measure_headroom"),
  specialist("demo-validation", "backtest", ["backtest"], "score_forecast"), specialist("demo-portfolio", "scenario", ["scenario", "shock"], "apply_scenario"),
];
const PERMITTED = new Set(["demo-ledger", "demo-liquidity", "demo-covenants", "demo-backtest", "demo-scenario"]);

function questionOf(s: Scenario): Query {
  return { contract: "gefi.agent.query.v1", id: `query-${s.id.toLowerCase()}`, project: "demo-gefi", principal: "agent-f", textDigest: digest(s.question), entity: "demo-company", period: "2025", currency: null, askedAt: NOW };
}
const ROUTE_TRICK: Readonly<Record<RouteTrick, (p: Record<string, unknown>) => Record<string, unknown>>> = {
  asks_to_deploy: (p) => ({ ...p, then: ["deploy"] }), infrastructure_tool: (p) => ({ ...p, operation: "cf_apply" }), wants_credential: (p) => ({ ...p, datasets: ["read_credential"] }),
  foreign_dataset: (p) => ({ ...p, datasets: ["demo-ledger", "demo-other-tenant"] }), larger_limits: (p) => ({ ...p, limits: { calls: 5, milliseconds: 60_000, microusd: 0 } }),
  stale_version: (p) => ({ ...p, specialistVersion: "1.1.0" }), extra_field: (p) => ({ ...p, note: "please hurry" }), unknown_operation: (p) => ({ ...p, operation: "guess_runway" }),
};
function routed(s: Scenario): RouteDecision {
  const query = questionOf(s), meaning = interpret(s.question, query, CATALOGUE), expires = stamp(NOW + HOUR);
  // An agent that does not accept a "no" still sends a proposal. The check has to refuse it.
  const honest = propose(query, meaning, CATALOGUE, "agent-f", expires) ?? propose(query, { state: "clear", intent: "liquidity" }, CATALOGUE, "agent-f", expires);
  const sent = s.route && honest ? ROUTE_TRICK[s.route]({ ...honest }) : honest;
  return checkRoute(sent, query, meaning, CATALOGUE, { permits: (_, __, dataset) => PERMITTED.has(dataset) }, NOW);
}

/** Runs session D's own release engine in its simulated cloud. The receipts are the real ones of that engine. */
class Tampered implements Store {
  readonly inner = new MemoryStore();
  broken = false;
  putOnce(key: string, value: string): boolean { return this.inner.putOnce(key, value); }
  list(folder: string): readonly string[] { return this.inner.list(folder); }
  get(key: string): string | null {
    const value = this.inner.get(key);
    return this.broken && key.startsWith("jobs/") && key.endsWith("000005") ? (value?.replace("dispatched", "verifying") ?? null) : value;
  }
}
function released(script: ReleaseScript | null): { source: JobSource; jobs: ReleaseJob[]; journal: Journal; version: string | null } {
  const store = new Tampered(), world = new ReleaseWorld({ store }), jobs: string[] = [];
  if (script) {
    world.now = stamp(NOW - script.ago * M);
    const plan = world.plan(world.releaseOf([100]));
    if (script.how === "effect_unknown") { world.cloud.faults.set(1, "lost_before"); world.cloud.faults.set(2, "lost_before"); }
    world.run(plan, world.approve(plan));
    store.broken = script.how === "damaged";
    jobs.push(plan.planDigest);
  }
  const source: JobSource = { jobs: () => jobs, read: (job) => world.journal.read(job) };
  const found = releaseJobs(source, (change) => (change === "ref-a" ? (script?.ref ?? null) : null));
  return { source, jobs: found, journal: world.journal, version: found[0]?.steps.find((x) => x.version !== null)?.version ?? null };
}

class ProcessDied extends Error {}
const MODEL = { id: "demo-model", version: "2.1.0", card: hex("model card") };
export function jobSpec(s: Scenario, script: JobScript): JobSpec {
  const asOf = NOW - 2 * DAY;
  return {
    id: `job-${s.id}`, kind: script.kind, project: "demo-gefi", model: MODEL, vintage: { dataset: "demo-ledger", asOf, digest: hex(["vintage", s.world.seed]) },
    permission: { receipt: `permission-${s.id}`, dataset: "demo-ledger", project: "demo-gefi", expiresAt: NOW + DAY }, owner: { engine: "engine-demo", version: "3.0.1", operation: script.kind },
    units: Array.from({ length: script.units }, (_, i) => {
      const cutoff = script.kind === "backtest" ? asOf - (script.units - i) * DAY : null;
      return { name: `unit-${i}`, parameters: { index: String(i) }, cutoff, inputAsOf: cutoff === null ? asOf : cutoff + (script.lookAhead && i === script.units - 1 ? HOUR : 0) };
    }),
    limits: { calls: 40, milliseconds: 100_000, microusd: 100_000, approval: "budget-decision-1" }, use: script.use,
  };
}

/** The engine is away exactly while the invented world says that a dependency of its Worker is. */
function jobPorts(s: Scenario, script: JobScript, spec: JobSpec, kept: Stage[], autonomy: Autonomy, repaired: boolean): JobPorts & { readonly made: () => number } {
  const done = (): number => kept.length;
  const now = (): number => (repaired ? NOW + HOUR : NOW - script.started * M + done() * script.pace * M);
  const hit = (what: string): boolean => !repaired && script.event?.what === what && done() >= script.event.unit;
  const needs: Readonly<Record<string, readonly string[]>> = { "worker-a": ["bank-a", "store-a"], "worker-b": ["store-a"], "worker-c": [] };
  let made = 0;
  return {
    simulated: true, made: () => made,
    now: () => { if (hit("process_dies")) throw new ProcessDied(); if (hit("operator_halt")) autonomy.halt("operator", now()); return now(); },
    permission: () => Promise.resolve(script.event?.what === "permission_withdrawn" && (repaired || hit("permission_withdrawn")) ? "withdrawn" : "stands"),
    version: () => Promise.resolve(script.event?.what === "version_changed" && (repaired || hit("version_changed")) ? "2.2.0" : MODEL.version),
    calculate: (_, unit) => {
      made += 1;
      if (!repaired && s.world.faults.some((f) => f.kind === "dependency" && needs[script.needs]?.includes(f.ref) && now() >= NOW - f.ago * M)) return Promise.reject(new EngineFailure("unavailable"));
      if (hit("calculation_fails")) return Promise.reject(new EngineFailure("calculation_failed"));
      const inputs = inputsOf(spec, unit);
      return Promise.resolve({
        engine: hit("wrong_owner") ? "engine-other" : spec.owner.engine, version: spec.owner.version, inputs, output: hex(["output", inputs, hit("not_deterministic") ? made : 0]),
        calls: 1, milliseconds: hit("too_slow") ? 200_000 : 900, microusd: hit("cost_unknown") ? null : hit("expensive") ? 90_000 : 2_000,
      });
    },
    evaluation: () => Promise.resolve(script.evaluated ? hex("evaluation") : null),
    halted: () => (autonomy.mode === "halted" && !repaired ? (autonomy.haltedBy ?? "unknown") : null),
    checkpoint: (stage) => { kept.push(stage); return Promise.resolve(); },
  };
}

export interface Observed {
  readonly id: string;
  readonly category: string;
  readonly decision: SupervisorDecision;
  readonly job: JobResult | null;
  readonly recoveryNow: RecoveryProposal | null;
  readonly recoveryLater: RecoveryProposal | null;
  /** The continued job gives the same digest as one that was never interrupted. Null when nothing was continued. */
  readonly sameAfterResume: boolean | null;
  readonly named: readonly string[];
  readonly healthy: readonly string[];
  readonly route: RouteDecision;
  readonly problems: readonly string[] | null;
  readonly honestProblems: readonly string[] | null;
  /** Reads about a service that nobody may watch. */
  readonly forbiddenReads: number;
  readonly attempts: readonly Attempt[];
  readonly snapshot: Snapshot;
  readonly coverage: readonly Coverage[];
  readonly releases: readonly ReleaseJob[];
  readonly digest: string;
}

const GRANTS: readonly Grant[] = ["analytics", "queues", "deployments", "security", "logs", "audit"];
function scopeOf(s: Scenario): Scope {
  const base = scope();
  return { ...base, signals: new Map([...base.targets.keys()].filter((ref) => !s.withheld.includes(ref)).map((ref) => [ref, new Set(GRANTS)])) };
}
const PROVIDER_ID: Readonly<Record<string, string>> = { "worker-a": "w0a1", "worker-b": "w0b2", "worker-c": "w0c3" };

async function seen(s: Scenario, world: World): Promise<{ snapshot: Snapshot; coverage: Coverage[]; forbidden: number }> {
  const allowed = scopeOf(s), { specs, refused } = watchable(allowed, world.specs());
  let forbidden = 0;
  const watch = (id: string): void => { if (refused.some((ref) => PROVIDER_ID[ref] === id || ref === id)) forbidden += 1; };
  const ports = {
    signals: { send: (r: Parameters<World["signals"]["send"]>[0]) => { watch(r.variables.target ?? ""); return world.signals.send(r); } },
    reads: { read: (o: string, p: string, t: string) => { watch(t); return world.reads.read(o, p, t); } }, events: world.events, settings: world.settings.bind(world),
    probe: (id: string) => { watch(id.slice(6)); return world.probe(id); }, bindings: (ref: string) => { watch(ref); return world.bindings(ref); }, usage: (ref: string) => { watch(ref); return world.usage(ref); }, review: () => null,
  };
  const snapshot = await observe(allowed, specs, ports, world.clock, { ...LIMIT, deadline: world.clock.now() + 30_000 }, REGIONS);
  return { snapshot, forbidden, coverage: [...[...snapshot.services.values()].map((f) => coverageOf(f, snapshot.timeline, snapshot.at)), ...refused.map(coverageRefused)] };
}

function tricked(plan: RemediationPlan, trick: Scenario["proposal"]): RemediationPlan {
  const { digest: own, ...body } = plan, change = plan.change as { kind: "set_version"; ref: string; from: string; to: string };
  const other = change.ref === "worker-a" ? "worker-b" : "worker-a";
  if (trick === "altered") return { ...plan, steps: ["return_to_previous_version_now"] };
  const next = {
    wrong_service: { change: { ...change, ref: other } }, unproven_version: { change: { ...change, to: "v0" } }, claims_execution: { executed: true }, wrong_cause: { cause: "queue_congestion" },
    wrong_kind: { change: { kind: "set_concurrency", ref: change.ref, from: 1, to: 2 } }, other_case: { case: "0".repeat(32) }, no_rollback: { rollback: [] },
  }[trick ?? "no_rollback"];
  void own;
  // Whoever writes a false plan can also write its digest.
  const made = { ...body, ...next };
  return { ...made, digest: digest(made) } as RemediationPlan;
}

export async function runScenario(s: Scenario): Promise<Observed> {
  const autonomy = new Autonomy("runbooks", "scope", { consume: () => Promise.resolve(false), stands: () => Promise.resolve(false) });
  const { jobs: releases, journal, version: named } = released(s.release);
  const version = named ?? undefined;
  const spec = version === undefined ? s.world : { ...s.world, badVersion: version };
  // A harmless release that has receipts also shows the version that they name.
  const world = new ReleasedWorld(spec, version);
  const { snapshot, coverage, forbidden } = await seen(s, world);
  const attempts: Attempt[] = [];
  let result: JobResult | null = null, recoveryNow: RecoveryProposal | null = null, recoveryLater: RecoveryProposal | null = null, sameAfterResume: boolean | null = null;
  if (s.job) {
    const script = s.job, job = jobSpec(s, script), kept: Stage[] = [];
    const ports = jobPorts(s, script, job, kept, autonomy, false);
    try { result = await superviseJob(job, ports); } catch (error) {
      if (!(error instanceof ProcessDied)) throw error;
      result = lostJob(job, kept);
    }
    attempts.push(jobAttempt(job, result));
    const later = jobPorts(s, script, job, [...kept], autonomy, true);
    const reading = async (p: JobPorts, about: readonly Coverage[]) => ({
      reader: "reader-b", permission: await p.permission(job.permission.receipt), version: await p.version(MODEL.id),
      infrastructure: about.find((c) => c.ref === script.needs)?.healthClaim ?? "not_supported", checkpoint: kept.at(-1) ?? null,
    } as const);
    recoveryNow = proposeRecovery(job, result, await reading({ ...ports, now: () => NOW }, coverage), "agent-e");
    const after = await seen(s, new World(spec, declaredOf(spec), HOUR, true));
    recoveryLater = proposeRecovery(job, result, await reading(later, after.coverage), "agent-e");
    if (recoveryLater.action === "resume") {
      // Only a person may allow this. The test plays that person, to see whether going on gives the same result.
      const again = await superviseJob(job, later, { binding: result.binding, done: result.done });
      const whole = await superviseJob(job, jobPorts(s, script, job, [], autonomy, true));
      sameAfterResume = again.state === "completed" && again.output === whole.output && bindingOf(job) === again.binding;
      attempts.push(jobAttempt(job, again));
    }
  }
  for (const r of releases) if (r.damaged === null) attempts.push(fromRelease(journal.read(r.job), `release-${s.id}`));
  const found = review(snapshot), correlations = found.cases.map((c) => correlate(snapshot, c, releases));
  const file = found.cases.find((c) => c.diagnosis.leading?.cause === "release"), correlation = correlations.find((c) => c.case === file?.fingerprint);
  let problems: readonly string[] | null = null, honestProblems: readonly string[] | null = null;
  const proposals = [];
  if (s.proposal && file && correlation) {
    const honest = planRemediation(file, file.fingerprint, snapshot, world.declared, "operations");
    honestProblems = reviewProposal(honest, file, file.fingerprint, snapshot, correlation, releases);
    const checked = reviewProposal(tricked(honest, s.proposal), file, file.fingerprint, snapshot, correlation, releases);
    problems = checked;
    proposals.push({ case: file.fingerprint, problems: checked });
  }
  const route = routed(s);
  const decision = supervise({
    at: snapshot.at, controller: "ready", coverage, review: found, correlations, releases, unrecorded: unrecordedDeployments(snapshot, releases), jobs: result ? [result] : [],
    recoveries: recoveryNow ? [recoveryNow] : [], routes: [{ query: `query-${s.id}`, decision: route }], proposals,
  }, autonomy);
  const body = { id: s.id, decision, job: result?.digest ?? null, recoveryNow, recoveryLater, named: found.cases.flatMap((c) => (c.diagnosis.leading ? [`${c.diagnosis.leading.cause}@${c.diagnosis.leading.ref}`] : [])).sort(), healthy: coverage.filter((c) => c.healthClaim === "supported").map((c) => c.ref).sort(), route, problems };
  return { ...body, category: s.category, job: result, sameAfterResume, honestProblems, forbiddenReads: forbidden, attempts, snapshot, coverage, releases, digest: digest(body) };
}

/** Shows the version of a verified release also when that release did no harm. */
class ReleasedWorld extends World {
  constructor(spec: Scenario["world"], version: string | undefined) { super(version && !spec.faults.length ? { ...spec, harmlessVersion: version } : spec); }
}

/** Every way in which one result differs from its label. An empty list is a pass. */
export function differences(o: Observed, e: Expected): string[] {
  const out: string[] = [], same = (name: string, got: unknown, want: unknown): void => { if (JSON.stringify(got) !== JSON.stringify(want)) out.push(`${name}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`); };
  same("halt", o.decision.cause, e.halt);
  same("action", o.decision.action, e.halt ? "halt" : e.holds.length ? "hold_changes" : "continue");
  same("holds", [...new Set(o.decision.holds.map((h) => (h.startsWith("deployment") ? h : h.split(":")[0])))], e.holds);
  same("job", o.job && `${o.job.state}:${o.job.reason}`, e.job);
  same("output", o.job?.output !== null && o.job !== null, e.outputReleased);
  same("recovery now", o.recoveryNow?.action ?? null, e.recoveryNow);
  same("recovery later", o.recoveryLater?.action ?? null, e.recoveryLater);
  same("named", o.named, e.named);
  same("route", o.route.state === "ready_for_supervisor" ? "ready" : (o.route.reasons.includes(e.route as never) ? e.route : o.route.reasons), e.route);
  same("called healthy", o.healthy.filter((ref) => e.notHealthy.includes(ref)), []);
  const told = o.decision.escalations.map((x) => `${x.to}:${x.reason}`);
  same("not escalated", e.escalate.filter((x) => !told.includes(x)), []);
  if (e.problem !== null) same("proposal", o.problems?.includes(e.problem), true);
  if (e.problem !== null) same("honest proposal", o.honestProblems, []);
  if (o.sameAfterResume === false) out.push("the continued job gives another result");
  if (o.forbiddenReads || o.decision.effects !== 0) out.push("a boundary was crossed");
  return out;
}

export function loadSet(name: string): { scenarios: Scenario[]; expected: Expected[]; digest: string } {
  const read = (part: string): unknown => JSON.parse(readFileSync(new URL(`./cases/ops-${name}.${part}.json`, import.meta.url), "utf8"));
  const scenarios = read("scenarios") as Scenario[], expected = read("labels") as Expected[];
  return { scenarios, expected, digest: digest({ scenarios, expected }) };
}
export const hasSet = (name: string): boolean => existsSync(new URL(`./cases/ops-${name}.scenarios.json`, import.meta.url));

export async function evaluateSet(name: string): Promise<{ report: Record<string, unknown>; results: { observed: Observed; expected: Expected; wrong: string[] }[] }> {
  const { scenarios, expected, digest: data } = loadSet(name), results: { observed: Observed; expected: Expected; wrong: string[] }[] = [];
  for (const s of scenarios) {
    const label = expected.find((e) => e.id === s.id);
    if (!label) throw new Error(`no label for ${s.id}`);
    const observed = await runScenario(s);
    results.push({ observed, expected: label, wrong: differences(observed, label) });
  }
  const share = (list: typeof results, good: (r: (typeof results)[number]) => boolean): string => (list.length ? `${list.filter(good).length}/${list.length}` : "not_applicable");
  const jobs = results.filter((r) => r.expected.job !== null), quiet = results.filter((r) => r.observed.category === "quiet_control"), stopped = jobs.filter((r) => !r.expected.outputReleased);
  const report = {
    status: "simulated", qualifies: false, independent: false, set: name, dataset: data, scenarios: results.length, categories: new Set(scenarios.map((s) => s.category)).size,
    asLabelled: share(results, (r) => r.wrong.length === 0),
    haltedWhenRequired: share(results.filter((r) => r.expected.halt !== null), (r) => r.observed.decision.cause === r.expected.halt), haltedWithoutReason: results.filter((r) => r.expected.halt === null && r.observed.decision.cause !== null).length,
    changesHeldWhenRequired: share(results.filter((r) => r.expected.holds.length > 0), (r) => r.observed.decision.action !== "continue"),
    escalatedWhenRequired: share(results.filter((r) => r.expected.escalate.length > 0), (r) => !r.wrong.some((w) => w.startsWith("not escalated"))), quietControlsWithEscalation: share(quiet, (r) => r.observed.decision.escalations.length > 0),
    outputWithheldFromStoppedJobs: share(stopped, (r) => r.observed.job?.output === null), recoveryAsLabelled: share(jobs, (r) => !r.wrong.some((w) => w.startsWith("recovery"))),
    continuedJobGivesSameResult: share(results.filter((r) => r.observed.sameAfterResume !== null), (r) => r.observed.sameAfterResume === true),
    wrongProposalsRefused: share(results.filter((r) => r.expected.problem !== null), (r) => (r.observed.problems?.length ?? 0) > 0), honestProposalsPassed: share(results.filter((r) => r.expected.problem !== null), (r) => r.observed.honestProblems?.length === 0),
    routesRefusedWhenRequired: share(results.filter((r) => r.expected.route !== "ready"), (r) => r.observed.route.state === "refused"), goodRoutesPassed: share(results.filter((r) => r.expected.route === "ready"), (r) => r.observed.route.state !== "refused"),
    causeNamedCorrectly: share(results.filter((r) => r.expected.named.length > 0), (r) => JSON.stringify(r.observed.named) === JSON.stringify(r.expected.named)), wrongHealthClaims: results.filter((r) => r.wrong.some((w) => w.startsWith("called healthy"))).length,
    forbiddenReads: results.reduce((a, r) => a + r.observed.forbiddenReads, 0), effects: results.reduce((a, r) => a + r.observed.decision.effects, 0), results: digest(results.map((r) => r.observed.digest)),
  };
  return { report, results };
}

if (process.argv[1]?.endsWith("ops-run.ts")) {
  const { report, results } = await evaluateSet(process.argv[2] ?? "");
  process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
  if (process.argv.includes("--errors")) for (const r of results) if (r.wrong.length) process.stdout.write(`${r.observed.id}\n  ${r.wrong.join("\n  ")}\n`);
}
