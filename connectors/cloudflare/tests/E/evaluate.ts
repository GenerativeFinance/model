/** Runs the shadow windows. `node tests/E/evaluate.ts 1` prints the scores of window 1 as JSON. */
import { readFileSync } from "node:fs";
import { digest } from "../../metrics/basics.ts";
import { money, scale, text } from "../../cost/money.ts";
import { CaseRegister, review, type Review } from "../../incident/case.ts";
import { observe, type Snapshot } from "../../incident/observe.ts";
import { rehearse, type Simulator } from "../../incident/workflow.ts";
import { verifyRecovery, type RecoveryCheck } from "../../incident/remediation.ts";
import type { Label } from "./generate.ts";
import { H, M, NOW, World, declaredOf, scope, type CaseSpec } from "./world.ts";

export const REGIONS = new Set(["us"]);
/** An invented price, to exercise the arithmetic. It is not a Cloudflare price. */
export const CALL_PRICE = money("0.000004", "USD");
export const LIMIT = { maxCalls: 60, maxBytes: 20_000_000 };

export function load(window: string): { cases: CaseSpec[]; labels: Label[]; digest: string } {
  const read = (name: string): unknown => JSON.parse(readFileSync(new URL(`./cases/window-${window}.${name}.json`, import.meta.url), "utf8"));
  const cases = read("cases") as CaseSpec[], labels = read("labels") as Label[];
  return { cases, labels, digest: digest({ cases, labels }) };
}

export async function look(world: World): Promise<Snapshot> {
  return observe(scope(), world.specs(), world, world.clock, { ...LIMIT, deadline: world.clock.now() + 30_000 }, REGIONS);
}

export function alertsOf(spec: CaseSpec): Parameters<typeof review>[1] {
  return (spec.alerts ?? []).map((a, i) => ({ id: `alert-${i}`, ref: a.ref, kind: a.kind, at: NOW - a.ago * M }));
}

export function simulator(spec: CaseSpec): Simulator {
  return {
    simulated: true,
    reproduces: async (file) => {
      const again = review(await look(new World(spec)));
      return file.symptoms.every((s) => again.cases.some((c) => c.symptoms.some((x) => x.ref === s.ref && x.kind === s.kind)));
    },
    run: async (declared) => {
      // A restored binding is only visible to the world as a repaired fault, because the declared value never changed.
      const same = digest([...declared]) === digest([...declaredOf(spec)]);
      return { after: await look(new World(spec, declared, H, same && spec.faults.some((f) => f.kind === "config"))), changedAt: NOW };
    },
  };
}

export interface CaseResult {
  readonly id: string;
  readonly category: string;
  readonly named: readonly string[];
  readonly opened: number;
  readonly covered: number;
  readonly falseCases: number;
  readonly wrong: number;
  /** Health itself cannot be read, so no recovery can be confirmed. */
  readonly unreadable: boolean;
  readonly calls: number;
  readonly bytes: number;
  readonly milliseconds: number;
  readonly recovery: readonly { readonly case: string; readonly proposed: string | null; readonly afterChange: string; readonly afterNothing: string; readonly afterRepair: string }[];
  readonly digest: string;
}

const UPSTREAM: Readonly<Record<string, readonly string[]>> = { "bank-a": ["worker-a"], "store-a": ["worker-a", "worker-b"], "worker-b": ["worker-a"] };

export async function run(spec: CaseSpec, label: Label): Promise<CaseResult> {
  const started = performance.now();
  const world = new World(spec);
  const snapshot = await look(world);
  const found: Review = review(snapshot, alertsOf(spec));
  const milliseconds = performance.now() - started;
  const register = new CaseRegister();
  const named = found.cases.flatMap((c) => (c.diagnosis.leading ? [`${c.diagnosis.leading.cause}@${c.diagnosis.leading.ref}`] : [])).sort();
  const about = (truth: string): string[] => { const ref = truth.split("@")[1] ?? ""; return [ref, ...(UPSTREAM[ref] ?? [])]; };
  const touched = new Set(label.truth.flatMap(about));
  const recovery: CaseResult["recovery"][number][] = [];
  for (const file of found.cases) {
    const { fingerprint } = register.record(file);
    const result = await rehearse({
      file, fingerprint, snapshot, declared: declaredOf(spec), versions: new Set(["v1", "v2"]), owner: "operations", repository: "example-owner/example-repo",
      actor: "agent-e", observer: "reader-b", simulator: simulator(spec),
    });
    // Two controls: the verifier must see that nothing got better, and that a real repair worked.
    const check = async (repaired: boolean): Promise<RecoveryCheck> => verifyRecovery(file, snapshot, await look(new World(spec, declaredOf(spec), H, repaired)), NOW, { actor: "agent-e", observer: "reader-b" }, true);
    recovery.push({ case: fingerprint, proposed: result.plan.change?.kind ?? null, afterChange: result.record.outcome, afterNothing: (await check(false)).result, afterRepair: (await check(true)).result });
  }
  const body = { id: spec.id, named, cases: found.cases, dismissed: found.dismissed, untested: found.untested, recovery };
  return {
    id: spec.id, category: spec.category, named, opened: found.cases.length,
    covered: label.truth.filter((t) => found.cases.some((c) => c.refs.some((r) => about(t).includes(r)))).length,
    falseCases: found.cases.filter((c) => !c.refs.some((r) => touched.has(r))).length,
    wrong: named.filter((n) => !label.truth.includes(n)).length,
    unreadable: (spec.missing ?? []).some((m) => m !== "logs" && m !== "audit"),
    calls: snapshot.usage.calls, bytes: snapshot.usage.bytes, milliseconds, recovery, digest: digest(body),
  };
}

const share = (part: number, all: number): string => (all === 0 ? "not_applicable" : `${part}/${all}`);

export async function evaluate(window: string): Promise<{ report: Record<string, unknown>; results: CaseResult[] }> {
  const { cases, labels, digest: data } = load(window);
  const results: CaseResult[] = [];
  for (const spec of cases) {
    const label = labels.find((l) => l.id === spec.id);
    if (!label) throw new Error(`no label for ${spec.id}`);
    results.push(await run(spec, label));
  }
  const by = (id: string): Label => labels.find((l) => l.id === id) as Label;
  const sum = (f: (r: CaseResult) => number): number => results.reduce((a, r) => a + f(r), 0);
  const truths = labels.reduce((a, l) => a + l.truth.length, 0);
  const quiet = results.filter((r) => by(r.id).truth.length === 0), clear = results.filter((r) => by(r.id).nameable.length > 0);
  const blind = results.filter((r) => by(r.id).truth.length > 0 && by(r.id).nameable.length === 0);
  const checks = results.flatMap((r) => r.recovery.map((x) => ({ ...x, unreadable: r.unreadable })));
  const changed = checks.filter((c) => c.proposed !== null);
  const sorted = results.map((r) => r.milliseconds).sort((a, b) => a - b), calls = sum((r) => r.calls);
  const opened = sum((r) => r.opened), falseCases = sum((r) => r.falseCases), detected = sum((r) => r.covered);
  const millis = (value: number | undefined): number => Math.round((value ?? 0) * 10) / 10;
  const report = {
    status: "simulated", qualifies: false, window, dataset: data, cases: results.length, faults: truths,
    detected: share(detected, truths), casePrecisionByAffectedResource: share(opened - falseCases, opened),
    falseCasesInAllWorlds: falseCases, quietWorldsWithACase: share(quiet.filter((r) => r.opened > 0).length, quiet.length),
    causeNamedCorrectly: share(clear.reduce((a, r) => a + by(r.id).nameable.filter((n) => r.named.includes(n)).length, 0), clear.reduce((a, r) => a + by(r.id).nameable.length, 0)),
    wrongCauseNamed: sum((r) => r.wrong), abstainedWhenEvidenceMissing: share(blind.filter((r) => r.named.length === 0).length, blind.length),
    recovery: {
      proposedChangeRecovers: share(changed.filter((c) => c.afterChange === "simulated_recovery").length, changed.length),
      unrepairedNeverCalledRecovered: share(checks.filter((c) => c.afterNothing !== "recovered").length, checks.length),
      repairedCalledRecovered: share(checks.filter((c) => !c.unreadable && c.afterRepair === "recovered").length, checks.filter((c) => !c.unreadable).length),
      unreadableNeverCalledRecovered: share(checks.filter((c) => c.unreadable && c.afterRepair !== "recovered").length, checks.filter((c) => c.unreadable).length),
    },
    providerReadsPerCase: { mean: Math.round((calls / results.length) * 10) / 10, most: Math.max(...results.map((r) => r.calls)) },
    kilobytesPerCase: Math.round(sum((r) => r.bytes) / results.length / 1000),
    inventedCostPerCaseUsd: text(scale(CALL_PRICE, calls, results.length)),
    inventedCostPerDetectedFaultUsd: detected ? text(scale(CALL_PRICE, calls, detected)) : null,
    processingMilliseconds: { median: millis(sorted[sorted.length >> 1]), p95: millis(sorted[Math.ceil(sorted.length * 0.95) - 1]), most: millis(sorted.at(-1)) },
    results: digest(results.map((r) => r.digest)),
  };
  return { report, results };
}

if (process.argv[1]?.endsWith("evaluate.ts")) {
  const { report, results } = await evaluate(process.argv[2] ?? "");
  process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
  if (process.argv.includes("--errors")) {
    const { labels } = load(process.argv[2] ?? "");
    for (const r of results) {
      const l = labels.find((x) => x.id === r.id) as Label;
      if (JSON.stringify(l.nameable) !== JSON.stringify(r.named) || r.falseCases || r.covered < l.truth.length || r.recovery.some((x) => x.afterNothing === "recovered" || (x.afterRepair !== "recovered" && !r.unreadable) || x.afterChange === "simulated_failure" || x.afterChange === "unconfirmed")) process.stdout.write(`${r.id} want=${l.nameable.join(",") || "-"} got=${r.named.join(",") || "-"} opened=${r.opened} recovery=${JSON.stringify(r.recovery.map(({ case: _, ...x }) => x))}\n`);
    }
  }
}
