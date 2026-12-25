/** Writes the two shadow windows. `node tests/E/generate.ts 1` prints window 1. Labels sit in a file of their own. */
import type { CaseSpec, Fault } from "./world.ts";

export interface Label {
  readonly id: string;
  /** What is wrong, as `cause@resource`. Empty for a quiet world. */
  readonly truth: readonly string[];
  /** What a careful reviewer should name. It is shorter than `truth` when the evidence does not allow more. */
  readonly nameable: readonly string[];
}

interface Style {
  readonly traffic: readonly number[];
  readonly ago: readonly number[];
  readonly share: readonly number[];
  readonly samples: readonly number[];
  readonly seed: number;
}

export const STYLES: Readonly<Record<string, Style>> = {
  "1": { traffic: [4_000, 9_000, 20_000], ago: [35, 45, 60, 75, 90], share: [900, 2_000, 4_000], samples: [10, 20], seed: 11_000 },
  "2": { traffic: [2_500, 6_500, 40_000, 15_000], ago: [38, 52, 68, 83, 104], share: [600, 1_400, 3_100, 5_200], samples: [8, 25, 50], seed: 72_000 },
};

const CAUSE: Readonly<Record<Fault["kind"], string>> = {
  release: "release", config: "configuration_mismatch", permission: "permission_failure", dependency: "dependency_outage",
  queue: "queue_congestion", usage: "usage_growth", delay: "telemetry_delay", database: "database_errors",
};
const WORKERS = ["worker-a", "worker-b", "worker-c"];

export function generate(window: string): { cases: CaseSpec[]; labels: Label[] } {
  const style = STYLES[window];
  if (!style) throw new Error("unknown window");
  const cases: CaseSpec[] = [], labels: Label[] = [];
  const pick = <T>(list: readonly T[], i: number): T => list[i % list.length] as T;
  const add = (category: string, i: number, spec: Partial<CaseSpec> & { faults: readonly Fault[] }, nameable = true): void => {
    const id = `w${window}-${category}-${i + 1}`;
    cases.push({ id, category, seed: style.seed + cases.length * 7, traffic: pick(style.traffic, i + cases.length), sample: 1, ...spec });
    const truth = spec.faults.map((f) => `${CAUSE[f.kind]}@${f.ref}`).sort();
    labels.push({ id, truth, nameable: nameable ? truth : [] });
  };
  const fault = (kind: Fault["kind"], ref: string, i: number): Fault => ({ kind, ref, ago: pick(style.ago, i), share: pick(style.share, i) });
  const turn = Number(window) - 1;
  for (let i = 0; i < 6; i += 1) {
    const worker = pick(WORKERS, i + turn), external = pick(["bank-a", "store-a"], i + turn);
    add("failed_release", i, { faults: [fault("release", worker, i)] });
    add("queue_congestion", i, { faults: [{ kind: "queue", ref: "worker-b", ago: pick(style.ago, i) }], ...(i % 2 ? { deployments: [["worker-c", 50]] } : {}) });
    add("dependency_outage", i, { faults: [fault("dependency", external, i)], ...(i % 3 === 2 ? { deployments: [["worker-c", pick(style.ago, i)]] } : {}) });
    add("configuration_mismatch", i, { faults: [fault("config", worker, i + 1)] });
    add("permission_failure", i, { faults: [fault("permission", worker, i + 2)], poison: i % 2 === 0 });
    add("delayed_telemetry", i, { faults: [{ kind: "delay", ref: worker, ago: pick(style.ago, i) }] });
    add("sampled_analytics", i, i % 2
      ? { faults: [], sample: pick(style.samples, i), alerts: [{ ref: worker, kind: "errors", ago: 10 }] }
      : { faults: [{ ...fault("release", worker, i), share: 3_000 }], sample: pick(style.samples, i) });
    add("cost_anomaly", i, { faults: [{ kind: "usage", ref: worker, ago: 60 + pick(style.ago, i) }] });
    add("false_alarm", i, { faults: [], alerts: [{ ref: worker, kind: pick(["errors", "latency", "backlog"] as const, i), ago: 12 }, { ref: worker, kind: pick(["errors", "latency", "backlog"] as const, i), ago: 7 }], ...(i % 2 ? { deployments: [[worker, 20]] } : {}) });
    add("concurrent_incidents", i, { faults: [fault(pick(["release", "config", "permission"] as const, i), "worker-c", i), i % 2 ? fault("dependency", external, i + 1) : { kind: "queue", ref: "worker-b", ago: pick(style.ago, i + 3) }] });
    const lost = pick([["release", "deployments"], ["config", "bindings"], ["permission", "logs"]] as const, i);
    add("missing_evidence", i, { faults: [fault(lost[0], worker, i)], missing: [lost[1]] }, false);
  }
  return { cases, labels };
}

if (process.argv[1]?.endsWith("generate.ts")) {
  const { cases, labels } = generate(process.argv[2] ?? "");
  const lines = (rows: readonly unknown[]): string => `[\n${rows.map((r) => `  ${JSON.stringify(r)}`).join(",\n")}\n]\n`;
  process.stdout.write(process.argv[3] === "labels" ? lines(labels) : lines(cases));
}
