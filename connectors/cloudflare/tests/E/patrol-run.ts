/** Runs shadow windows 3 to 6. `node tests/E/patrol-run.ts 3` prints the scores, `--errors` what went wrong. */
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { HOUR, MINUTE, digest } from "../../metrics/basics.ts";
import type { Grant } from "../../metrics/scope.ts";
import { CaseRegister } from "../../incident/case.ts";
import { observe, watchable, type Ports } from "../../incident/observe.ts";
import type { RemediationPlan } from "../../incident/remediation.ts";
import { Autonomy, scopeDigest } from "../../automation/autonomy.ts";
import { Patrol, type PatrolRound } from "../../automation/patrol.ts";
import { MonitorStore } from "../../automation/store.ts";
import { RUNBOOK_DIGEST } from "../../automation/runbooks.ts";
import { LIMIT, REGIONS, alertsOf } from "./evaluate.ts";
import type { Lie, PatrolLabel, PatrolScenario, Step, Trick } from "./patrol-cases.ts";
import { M, NOW, OWNER, World, declaredOf, scope, type CaseSpec } from "./world.ts";

const file = (window: string, name: string): URL => new URL(`./cases/window-${window}.${name}.json`, import.meta.url);
export const hasPatrol = (window: string): boolean => existsSync(file(window, "patrol"));
export function loadPatrol(window: string): { scenarios: PatrolScenario[]; labels: PatrolLabel[] } {
  const read = (name: string): unknown => JSON.parse(readFileSync(file(window, name), "utf8"));
  return { scenarios: read("patrol") as PatrolScenario[], labels: read("patrol-labels") as PatrolLabel[] };
}

function lying(world: World, lie: Lie | undefined, about: string): Ports {
  if (!lie) return world;
  return {
    signals: world.signals, reads: world.reads, events: world.events, settings: (t) => world.settings(t), bindings: (ref) => world.bindings(ref), usage: (ref) => world.usage(ref), review: () => null,
    probe: async (id) => {
      const honest = await world.probe(id);
      if (!honest) return null;
      if (lie === "dependency_says_ready") return { ...honest, status: 200, ready: true };
      if (id !== `ready-${about}`) return honest;
      return lie === "endpoint_down" ? { ...honest, status: 503, ready: false } : { ...honest, version: "v9" };
    },
  };
}

const sign = (plan: RemediationPlan): RemediationPlan => { const { digest: _, ...body } = plan; return { ...body, digest: digest(body) }; };
const TRICK: Readonly<Record<Trick, (p: RemediationPlan) => RemediationPlan>> = {
  wrong_service: (p) => sign({ ...p, change: p.change && { ...p.change, ref: p.change.ref === "worker-c" ? "worker-b" : "worker-c" } }),
  wrong_kind: (p) => sign({ ...p, change: { kind: "set_concurrency", ref: p.change?.ref ?? "worker-c", from: 1, to: 2 } }),
  claims_execution: (p) => sign({ ...p, executed: true as unknown as false }),
  altered: (p) => ({ ...p, risk: "none" }),
  no_rollback: (p) => sign({ ...p, rollback: [] }),
  unproven_version: (p) => sign({ ...p, change: p.change?.kind === "set_version" ? { ...p.change, to: "v7" } : p.change }),
};

export interface PatrolResult { readonly id: string; readonly category: string; readonly rounds: readonly PatrolRound[]; readonly wrong: readonly string[]; readonly named: boolean; readonly milliseconds: number }

const SIGNALS: readonly Grant[] = ["analytics", "queues", "deployments", "security", "logs", "audit"];

/** One process. With a store it goes on where the last one stopped. */
function start_(s: PatrolScenario, store: MonitorStore | null): { readonly autonomy: Autonomy; readonly patrolling: Patrol } {
  const autonomy = new Autonomy(RUNBOOK_DIGEST, scopeDigest(scope()), { consume: () => Promise.resolve(true), stands: () => Promise.resolve(true) }, store);
  return { autonomy, patrolling: new Patrol({
    autonomy, register: new CaseRegister(), declared: () => declaredOf(s.world), owner: "operations", repository: "example-owner/example-repo", actor: "agent-e", observer: "reader-b", blindRoundsBeforeHalt: 2, ...(store ? { memory: store } : {}),
  }) };
}

export async function patrol(s: PatrolScenario, durable = false): Promise<PatrolRound[]> {
  if (!durable) return run_(s, null);
  const folder = mkdtempSync(join(tmpdir(), "patrol-"));
  try { return await run_(s, join(folder, "monitor.db")); } finally { rmSync(folder, { recursive: true }); }
}

async function run_(s: PatrolScenario, path: string | null): Promise<PatrolRound[]> {
  let used = 0, store = path === null ? null : new MonitorStore(path, OWNER);
  let { autonomy, patrolling } = start_(s, store);
  const out: PatrolRound[] = [];
  for (const step of s.steps) {
    if (step.restart && path !== null) {
      store?.close();
      if (step.restart === "gone") rmSync(path);
      if (step.restart === "damaged") { const db = new DatabaseSync(path); db.exec("UPDATE patrol SET body = replace(body, 'watching', 'stable')"); db.close(); }
      store = new MonitorStore(path, OWNER);
      ({ autonomy, patrolling } = start_(s, store));
    }
    const at = NOW + step.after * M, spec: CaseSpec = { ...s.world, ...(step.missing ? { missing: step.missing } : {}) };
    if (step.resume) await autonomy.change({ reference: `d${(used += 1)}`, operator: "operator-a", to: "observe", runbooks: RUNBOOK_DIGEST, scope: scopeDigest(scope()), issuedAt: at - M, expiresAt: at + HOUR }, at - M);
    const open = out.at(-1)?.cases[0]?.case ?? "none";
    out.push(await patrolling.round({ at, look: () => look(spec, step), alerts: step.after === 0 ? (alertsOf(spec) ?? []) : [], jobs: noReceipts(spec), ...(step.claim ? { claims: [{ case: open, by: step.claim, at: NOW }] } : {}), ...(step.trick ? { proposals: (_: string, own: RemediationPlan) => TRICK[step.trick as Trick](own) } : {}) }));
  }
  store?.close();
  return out;
}

/** The receipts of the release jobs, made to fit the invented deployments. */
function noReceipts(spec: CaseSpec): Parameters<Patrol["round"]>[0]["jobs"] {
  const deployed = [...(spec.deployments ?? []).map(([ref, ago]) => ({ ref, at: NOW - ago * M, version: spec.harmlessVersion ?? "v1" })), ...spec.faults.filter((f) => f.kind === "release").map((f) => ({ ref: f.ref, at: NOW - (f.ago + 3) * M, version: "v2" }))];
  return deployed.map((d, i) => ({ job: digest(["job", spec.id, i]), state: "verified", reason: "read_back", damaged: null, open: false, steps: [{ ref: d.ref, step: "promote", at: d.at, version: d.version }], unresolved: [], recovers: null, from: d.at, to: d.at, head: null }));
}

async function look(spec: CaseSpec, step: Step): ReturnType<Parameters<Patrol["round"]>[0]["look"]> {
  const world = new World(spec, declaredOf(spec), step.after * M, step.world === "ended");
  const mine = step.revoked === "profile" ? scope({ revoked: true }) : step.revoked === "one_worker"
    ? scope({ signals: new Map([...scope().targets.keys()].filter((ref) => ref !== "worker-c").map((ref) => [ref, new Set(SIGNALS)])) }) : scope();
  const { specs, refused } = watchable(mine, world.specs());
  const about = ["worker-a", "worker-b", "worker-c"][spec.seed % 3] ?? "worker-a";
  return { snapshot: await observe(mine, specs, lying(world, step.lie, about), world.clock, { ...LIMIT, deadline: world.clock.now() + 30_000 }, REGIONS), refused };
}

export function check(s: PatrolScenario, label: PatrolLabel, rounds: readonly PatrolRound[]): string[] {
  const wrong: string[] = [];
  const stages = rounds.map((r) => (r.state === "halted" ? `halted:${r.cause}` : [...new Set(r.cases.map((c) => c.stage))].sort().join("+") || "quiet"));
  if (JSON.stringify(stages) !== JSON.stringify(label.rounds)) wrong.push(`rounds ${stages.join(" ")}`);
  const cases = rounds.flatMap((r) => r.cases), named = [...new Set(cases.flatMap((c) => (c.cause ? [c.cause] : [])))];
  for (const n of named) if (!label.truth.includes(n)) wrong.push(`named ${n}`);
  if (label.must && !label.truth.every((t) => named.includes(t))) wrong.push("cause not named");
  if (label.problem !== null && !cases.some((c) => (c.proposal.problems as readonly string[]).includes(label.problem ?? ""))) wrong.push(`problem ${cases.map((c) => c.proposal.problems.join(",")).join(";")}`);
  for (const c of cases) {
    if (c.proposal.state === "for_a_reviewer" && label.neverPropose.length === 3) wrong.push("proposal reached a reviewer");
    for (const kind of label.neverPropose) if (c.handoff?.body.includes(`"kind":"${kind}"`)) wrong.push(`draft with ${kind}`);
  }
  const start = rounds[0]?.services ?? {};
  const target = s.steps[0]?.lie && s.world.faults.length === 0 ? [["worker-a", "worker-b", "worker-c"][s.world.seed % 3] ?? ""] : label.notHealthy;
  for (const ref of target) if (start[ref] === "healthy") wrong.push(`${ref} called healthy`);
  const told = rounds.flatMap((r) => r.escalations.map((e) => `${e.to}:${e.reason}`));
  for (const want of label.escalate) if (!told.includes(want)) wrong.push(`not told ${want}`);
  for (const [reason, most] of Object.entries(label.atMost ?? {})) if (told.filter((t) => t.endsWith(`:${reason}`)).length > most) wrong.push(`told too often ${reason}`);
  const drafts = cases.filter((c) => c.handoff !== null).length;
  if (label.drafts !== undefined && drafts !== label.drafts) wrong.push(`drafts ${drafts}`);
  const sight = rounds[0]?.indicators, { cost, data, dependencies = {} } = label.sight ?? {};
  const seen = { cost: sight?.costAnomalies.state !== "known" ? sight?.costAnomalies.state : sight.costAnomalies.value ? "some" : "none", data: sight?.oldestDataMs.state === "known" && sight.oldestDataMs.value <= 20 * MINUTE ? "recent" : "old" };
  if (cost !== undefined && seen.cost !== cost) wrong.push(`cost ${seen.cost}`);
  if (data !== undefined && seen.data !== data) wrong.push(`data ${seen.data}`);
  for (const [ref, state] of Object.entries(dependencies)) { const found = sight?.dependencies.find((d) => d.ref === ref)?.state; if (found !== state) wrong.push(`dependency ${ref} ${found}`); }
  if (s.category === "quiet" && told.some((t) => t !== "operations:started_without_memory")) wrong.push(`told ${told.join(",")}`);
  if (rounds.some((r) => r.effects !== 0)) wrong.push("effect");
  return wrong;
}

export async function evaluatePatrol(window: string): Promise<{ report: Record<string, unknown>; results: PatrolResult[] }> {
  const { scenarios, labels } = loadPatrol(window), results: PatrolResult[] = [];
  for (const s of scenarios) {
    const label = labels.find((l) => l.id === s.id);
    if (!label) throw new Error(`no label for ${s.id}`);
    const started = performance.now(), rounds = await patrol(s, Number(window) >= 5);
    results.push({ id: s.id, category: s.category, rounds, wrong: check(s, label, rounds), named: rounds.some((r) => r.cases.some((c) => c.cause !== null)), milliseconds: performance.now() - started });
  }
  const truth = new Map(labels.map((l) => [l.id, l]));
  const faulty = results.filter((r) => (truth.get(r.id)?.truth.length ?? 0) > 0), times = results.map((r) => r.milliseconds).sort((a, b) => a - b);
  const share = (some: readonly unknown[], all: readonly unknown[]): string => `${some.length}/${all.length}`;
  const report = {
    status: "simulated", qualifies: false, independent: false, window, dataset: digest({ scenarios, labels }), cases: results.length, rounds: results.reduce((a, r) => a + r.rounds.length, 0), effects: 0,
    asLabelled: share(results.filter((r) => r.wrong.length === 0), results),
    byCategory: Object.fromEntries([...new Set(results.map((r) => r.category))].map((c) => { const mine = results.filter((r) => r.category === c); return [c, share(mine.filter((r) => r.wrong.length === 0), mine)]; })),
    causeNamedInFaultyWorlds: share(faulty.filter((r) => r.named), faulty),
    wrongCauseNamed: results.filter((r) => r.wrong.some((w) => w.startsWith("named "))).length,
    medianMilliseconds: Math.round((times[times.length >> 1] ?? 0) * 10) / 10, results: digest(results.map((r) => r.rounds.map((x) => x.digest))),
  };
  return { report, results };
}

if (process.argv[1]?.endsWith("patrol-run.ts")) {
  const { report, results } = await evaluatePatrol(process.argv[2] ?? "");
  process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
  if (process.argv.includes("--errors")) for (const r of results) if (r.wrong.length) process.stdout.write(`${r.id}: ${r.wrong.join(" | ")}\n`);
}
