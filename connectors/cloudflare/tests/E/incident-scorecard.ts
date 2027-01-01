/** Offline comparison of deliberately competing explanations. No live ports or prices. */
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { digest } from "../../metrics/basics.ts";
import { MonitorStore } from "../../automation/store.ts";
import { review } from "../../incident/case.ts";
import { deploymentImpact } from "../../incident/impact.ts";
import type { ServiceFacts, Snapshot } from "../../incident/observe.ts";
import { planRemediation } from "../../incident/remediation.ts";
import { ruleFromUsage } from "../../cost/analysis.ts";
import { BudgetGuard } from "../../cost/budget.ts";
import { estimate, type RateCard } from "../../cost/charges.ts";
import { money, scale, text } from "../../cost/money.ts";
import { CALL_PRICE, look } from "./evaluate.ts";
import { check, loadPatrol, patrol } from "./patrol-run.ts";
import { M, NOW, OWNER, World, declaredOf, scope, type CaseSpec } from "./world.ts";

const worker = "worker-c";
const kinds = ["deployment_after_errors", "weak_control", "incomplete_logs", "concurrent_incidents", "older_usage_spike", "shared_queue", "wall_duration"] as const;
type Kind = (typeof kinds)[number];

function input(kind: Kind, seed: number): CaseSpec {
  const release = { kind: "release", ref: worker, ago: 60, share: 2_500 + seed * 50 } as const;
  const base: CaseSpec = { id: `${kind}-${seed}`, category: kind, seed, traffic: 11_000 + seed * 501, sample: seed % 2 + 1, faults: [release] };
  if (kind === "shared_queue") return { ...base, faults: [{ kind: "queue", ref: "worker-b", ago: 50 }] };
  if (kind === "wall_duration") return { ...base, faults: [], wallP99Us: 80_000 };
  if (kind === "concurrent_incidents") return {
    ...base, faults: [release, { kind: "permission", ref: "worker-a", ago: 53, share: 2_200 }], deployments: [["worker-a", 56]], harmlessVersion: "v9",
  };
  if (kind === "older_usage_spike") return { ...base, faults: [release, { kind: "usage", ref: worker, ago: 180 }] };
  return base;
}

function withFacts(snapshot: Snapshot, ref: string, facts: ServiceFacts): Snapshot {
  return { ...snapshot, services: new Map([...snapshot.services, [ref, facts]]) };
}

function competing(snapshot: Snapshot, kind: Kind): Snapshot {
  if (kind === "incomplete_logs") {
    const gap = { category: "log", reason: "not_yet_ingested", from: NOW - 55 * M, to: NOW - 50 * M, next: "read_again:log" } as const;
    const { digest: _, ...before } = snapshot.timeline;
    const timeline = { ...before, gaps: [...before.gaps, gap] };
    return { ...snapshot, timeline: { ...timeline, digest: digest(timeline) } };
  }
  if (kind === "shared_queue") {
    const other = snapshot.services.get(worker)!, consumer = snapshot.services.get("worker-b")!;
    if (other.spec.kind !== "worker" || consumer.spec.kind !== "worker") throw new Error("two workers required");
    return withFacts(snapshot, worker, { ...other, spec: { ...other.spec, policy: { ...other.spec.policy, queue: consumer.spec.policy.queue } } });
  }
  if (kind === "weak_control") {
    const control = snapshot.services.get("worker-a")!;
    if (!control.requests || !control.errors) throw new Error("control series required");
    return withFacts(snapshot, "worker-a", {
      ...control,
      requests: { ...control.requests, points: control.requests.points.map((point) => ({ ...point, value: 1 })) },
      errors: { ...control.errors, points: control.errors.points.map((point) => ({ ...point, value: 0 })) },
    });
  }
  if (kind === "deployment_after_errors") {
    const facts = snapshot.services.get(worker)!;
    const symptom = review(snapshot).cases.flatMap((file) => file.symptoms).find((s) => s.ref === worker && s.kind === "errors");
    if (symptom?.onset == null || !facts.requests || !facts.deployment || !("deployments" in facts.deployment)) throw new Error("dated release incident required");
    const [active, ...history] = facts.deployment.deployments;
    if (!active) throw new Error("active release required");
    const late = { ...active, at: symptom.onset + facts.requests.bucketMs };
    return withFacts(snapshot, worker, { ...facts, deployment: { ...facts.deployment, deployments: [late, ...history] } });
  }
  return snapshot;
}

const expected: Readonly<Record<Kind, string>> = {
  deployment_after_errors: "abstain",
  weak_control: "not_compared",
  incomplete_logs: "abstain",
  concurrent_incidents: "permission_failure+release:rose_elsewhere_too",
  older_usage_spike: "release_with_usage_alternative",
  shared_queue: "hold_concurrency",
  wall_duration: "paired_runtime",
};

async function measure(kind: Kind, seed: number) {
  const fixture = input(kind, seed), start = performance.now();
  const snapshot = competing(await look(new World(fixture)), kind);
  const found = review(snapshot).cases;
  const about = kind === "shared_queue" ? "worker-b" : worker;
  const file = found.find((item) => item.refs.includes(about));
  if (!file) throw new Error(`expected a case for ${fixture.id}`);
  const plan = planRemediation(file, file.fingerprint, snapshot, declaredOf(fixture), "operations");
  const leading = file.diagnosis.leading?.cause ?? "abstain";
  const impact = deploymentImpact(snapshot, worker)[0]?.finding ?? "unknown";
  const runtime = file.runtime?.find((item) => item.ref === worker)?.evidence;
  let outcome: string;
  switch (kind) {
    case "weak_control": outcome = impact; break;
    case "concurrent_incidents": outcome = `${found.map((item) => item.diagnosis.leading?.cause ?? "abstain").sort().join("+")}:${impact}`; break;
    case "older_usage_spike": outcome = leading === "release" && file.diagnosis.alternatives.some((h) => h.cause === "usage_growth" && !h.ruledOut) ? "release_with_usage_alternative" : leading; break;
    case "shared_queue": outcome = plan.change?.kind === "set_concurrency" ? "proposes_concurrency" : "hold_concurrency"; break;
    case "wall_duration": outcome = runtime?.wall.peak?.value === 80_000 && (runtime.cpu.peak?.value ?? Infinity) < 16_000 ? "paired_runtime" : "wall_only"; break;
    default: outcome = leading;
  }
  return {
    evidence: { id: fixture.id, outcome, expected: expected[kind], rootCauseEstablished: file.diagnosis.established, executed: plan.executed, digest: file.evidence },
    milliseconds: performance.now() - start, calls: snapshot.usage.calls, bytes: snapshot.usage.bytes,
  };
}

function allocation() {
  const usage = new Map<string, number | null>([["demo-gefi", 300], ["other-project", 100]]);
  const rule = ruleFromUsage("synthetic-usage", "worker", usage);
  const incomplete = ruleFromUsage("synthetic-usage", "worker", new Map([...usage, ["missing-project", null]]));
  if (rule.state !== "known" || incomplete.state !== "unavailable") throw new Error("shared cost evidence was lost");
  const to = NOW, from = to - 60 * M;
  const payer = scope();
  const price = money("0.04", "USD");
  const rates: RateCard = { version: "synthetic-1", source: "invented", rates: [{ service: "worker", unit: "request", from, to, per: 1, price }] };
  const report = estimate(payer, [{ id: "shared-hour", service: "worker", ref: null, from, to, unit: "request", quantity: 400 }], rates, "USD", { from, to }, [rule.rule]);
  return { allocatedEstimate: report.total ? text(report.total) : null, currency: "USD", withMissingUsage: incomplete.reason };
}

function budgetReplay() {
  const folder = mkdtempSync(join(tmpdir(), "monitor-score-")), path = join(folder, "monitor.db");
  const limit = money("1", "USD"), policy = { project: OWNER.project, limit, maxCalls: 1, approval: "current", expiresAt: NOW + 60 * M };
  function session<T>(approval: string, work: (guard: BudgetGuard) => T): T {
    const store = new MonitorStore(path, OWNER);
    try { return work(new BudgetGuard({ ...policy, approval }, store)); } finally { store.close(); }
  }
  try {
    session("current", (guard) => {
      if (!guard.reserve("unfinished", limit, 1, NOW).granted) throw new Error("could not seed budget");
      guard.shutDown("review_required");
    });
    const preview = session("candidate", (guard) => guard.preview("repeat", limit, 1, NOW));
    return session("current", (guard) => ({ spent: text(guard.spent(NOW)), preview, retainedHalt: guard.stopped }));
  } finally { rmSync(folder, { recursive: true }); }
}

async function restartAlerts() {
  const { scenarios, labels } = loadPatrol("5");
  const selected = scenarios.filter((scenario) => scenario.category === "duplicates");
  const runs = [];
  for (const scenario of selected) {
    const label = labels.find((label) => label.id === scenario.id);
    if (!label) throw new Error("duplicate alert label missing");
    const rounds = await patrol(scenario, true);
    runs.push({ id: scenario.id, rounds: rounds.length, wrong: check(scenario, label, rounds), effects: rounds.reduce((sum, round) => sum + round.effects, 0) });
  }
  return { cases: runs.length, matched: runs.filter((run) => run.wrong.length === 0).length, effects: runs.reduce((sum, run) => sum + run.effects, 0), digest: digest(runs) };
}

const seeds = Array.from({ length: 8 }, (_, i) => i + 1);
const rows: Awaited<ReturnType<typeof measure>>[] = [];
for (const kind of kinds) for (const seed of seeds) rows.push(await measure(kind, seed));
const cases = rows.map((row) => row.evidence);
const elapsed = rows.map((row) => row.milliseconds).sort((a, b) => a - b);
const calls = rows.reduce((sum, row) => sum + row.calls, 0), bytes = rows.reduce((sum, row) => sum + row.bytes, 0);
const p = (fraction: number) => Number(elapsed[Math.ceil(elapsed.length * fraction) - 1]!.toFixed(2));
const scorecard = {
  integration: "mock", independent: false, qualifies: false, inputs: digest({ fixtures: kinds.flatMap((kind) => seeds.map((seed) => input(kind, seed))), expected }), results: digest(cases),
  cases: cases.length, matched: cases.filter((row) => row.outcome === row.expected).length,
  established: cases.filter((row) => row.rootCauseEstablished).length, effects: cases.filter((row) => row.executed).length,
  calls, bytes, syntheticReadCostUsd: text(scale(CALL_PRICE, calls, cases.length)), elapsedMs: { p50: p(0.5), p95: p(0.95) }, allocation: allocation(),
  budgetReplay: budgetReplay(), restartAlerts: await restartAlerts(),
  breakdown: kinds.map((kind) => ({ kind, outcomes: cases.filter((row) => row.id.startsWith(`${kind}-`)).map((row) => row.outcome), expected: expected[kind] })),
};
console.log(JSON.stringify(scorecard));
if (process.argv.includes("--check") && (scorecard.matched !== scorecard.cases || scorecard.effects !== 0 || scorecard.established !== 0 ||
  scorecard.allocation.allocatedEstimate !== "12" || scorecard.allocation.withMissingUsage !== "usage_not_measured" ||
  scorecard.budgetReplay.retainedHalt !== "review_required" || scorecard.budgetReplay.preview.granted ||
  scorecard.restartAlerts.matched !== scorecard.restartAlerts.cases || scorecard.restartAlerts.effects !== 0)) process.exitCode = 1;
