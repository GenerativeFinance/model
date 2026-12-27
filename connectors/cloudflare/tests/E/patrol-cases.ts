/**
 * Writes shadow windows 3 and 4: the same case seen over several rounds, with evidence that misleads. `node
 * tests/E/patrol-cases.ts 3` prints window 3. Windows 5 and 6 add restarts and what a round says about its own sight. Labels are in a file of their own, and no detection code is imported here.
 */
import type { CaseSpec, Fault } from "./world.ts";

/** What the provider says wrongly or differently in one round. */
export type Lie = "endpoint_down" | "endpoint_other_version" | "dependency_says_ready";
export type Trick = "wrong_service" | "wrong_kind" | "claims_execution" | "altered" | "no_rollback" | "unproven_version";
export interface Step {
  /** Minutes after the first look. */
  readonly after: number;
  /** `ended`: the fault ended at the first look. `back`: it acts again. */
  readonly world: "faulty" | "ended" | "back";
  readonly lie?: Lie;
  readonly trick?: Trick;
  readonly claim?: "person" | "automation";
  readonly missing?: CaseSpec["missing"];
  readonly revoked?: "profile" | "one_worker";
  /** The process ended before this round. `damaged`: what it had stored cannot be read any more. `gone`: the file is missing. */
  readonly restart?: "clean" | "damaged" | "gone";
  /** An operator ends a halt before this round. */
  readonly resume?: boolean;
}
export interface PatrolScenario { readonly id: string; readonly category: string; readonly world: CaseSpec; readonly steps: readonly Step[] }
export interface PatrolLabel {
  readonly id: string;
  /** The only causes that may be named, as `cause@resource`. Naming none is always allowed unless `must`. */
  readonly truth: readonly string[];
  readonly must: boolean;
  /** One entry for each round: `halted:<cause>` or the stages of the cases, or `quiet`. */
  readonly rounds: readonly string[];
  readonly problem: string | null;
  /** Kinds of change that must never reach a reviewer. */
  readonly neverPropose: readonly string[];
  readonly notHealthy: readonly string[];
  readonly escalate: readonly string[];
  /** Reasons that may be told only so often. */
  readonly atMost?: Readonly<Record<string, number>>;
  /** Drafts over all rounds. */
  readonly drafts?: number;
  /** What the first round must say about its own sight. `cost` and `data` name the state of the reading, and `some` or `none`. */
  readonly sight?: { readonly cost?: string; readonly data?: string; readonly dependencies?: Readonly<Record<string, string>> };
}

interface Style { readonly seed: number; readonly traffic: readonly number[]; readonly ago: readonly number[]; readonly share: readonly number[]; readonly lead: readonly number[]; readonly gap: readonly number[] }
export const PATROL_STYLES: Readonly<Record<string, Style>> = {
  "3": { seed: 310_000, traffic: [4_500, 11_000, 22_000], ago: [40, 55, 70], share: [1_500, 2_600, 4_100], lead: [3, 7, 12], gap: [35, 40] },
  "5": { seed: 1_420_000, traffic: [6_000, 14_000, 27_000], ago: [42, 52, 66], share: [1_800, 2_900, 4_600], lead: [4], gap: [35, 45] },
  "6": { seed: 2_960_000, traffic: [4_000, 9_500, 19_000, 33_000], ago: [45, 57, 71, 84], share: [1_300, 2_200, 3_700, 5_600], lead: [3], gap: [38, 50, 65] },
  "4": { seed: 870_000, traffic: [3_000, 7_500, 17_000, 38_000], ago: [44, 58, 73, 88], share: [1_100, 1_900, 3_400, 5_300], lead: [2, 5, 9, 16], gap: [36, 45, 60] },
};
const CAUSE: Readonly<Record<string, string>> = { release: "release", config: "configuration_mismatch", permission: "permission_failure", dependency: "dependency_outage", queue: "queue_congestion", database: "database_errors" };
const WORKERS = ["worker-a", "worker-b", "worker-c"] as const;
export const PATROL_CATEGORIES = [
  "misleading_correlation", "delayed_telemetry", "unavailable_resource", "conflicting_evidence", "revoked_permission", "wrong_proposal", "recovery", "relapse", "false_repair_claim", "quiet",
] as const;
export const WATCH_CATEGORIES = [
  "restart_open", "restart_recovery", "restart_halt", "damaged_memory", "missing_memory", "duplicates", "stale_data", "dependency", "cost_anomaly", "repeated_failure", "pause", "quiet",
] as const;
export const EACH = 6;

export function generatePatrol(window: string): { scenarios: PatrolScenario[]; labels: PatrolLabel[] } {
  const style = PATROL_STYLES[window];
  if (!style) throw new Error("unknown window");
  const scenarios: PatrolScenario[] = [], labels: PatrolLabel[] = [], turn = window === "3" ? 0 : 1;
  const pick = <T>(list: readonly T[], i: number): T => list[(i + turn) % list.length] as T;
  const add = (category: string, i: number, world: Partial<CaseSpec>, steps: readonly Step[], want: Partial<PatrolLabel> & { rounds: readonly string[] }): void => {
    const id = `w${window}-${category}-${i + 1}`, n = scenarios.length, faults = world.faults ?? [];
    scenarios.push({ id, category, steps, world: { id, category, seed: style.seed + n * 17, traffic: pick(style.traffic, n), sample: 1, faults, ...world } });
    labels.push({ id, truth: faults.flatMap((f) => (CAUSE[f.kind] ? [`${CAUSE[f.kind]}@${f.ref}`] : [])), must: false, problem: null, neverPropose: [], notHealthy: faults.map((f) => f.ref), escalate: [], ...want });
  };
  const fault = (kind: Fault["kind"], ref: string, i: number): Fault => ({ kind, ref, ago: pick(style.ago, i), share: pick(style.share, i) });
  const first: Step = { after: 0, world: "faulty" };

  const none = ["set_version", "set_binding", "set_concurrency"], blind = ["operations:started_without_memory"];
  if (Number(window) >= 5) {
    for (let i = 0; i < EACH; i += 1) {
      const worker = pick(WORKERS, i), gap = pick(style.gap, i), second = 60, third = second + gap, restart = "clean" as const;
      const kind = pick(["release", "config", "permission"] as const, i), faults = [fault(kind, worker, i)];
      const cause = `cause_${CAUSE[kind]}`;
      add("restart_open", i, { faults }, [first, { after: 10, world: "faulty", restart }, { after: 20, world: "faulty", restart }],
        { must: true, rounds: ["watching", "watching", "watching"], escalate: blind, atMost: { [cause]: 1, started_without_memory: 1 }, drafts: 1 });
      add("restart_recovery", i, { faults }, [first, { after: second, world: "ended", restart }, { after: second + 10, world: "ended", restart }, { after: third + 10, world: "ended", restart }, { after: third + 70, world: "back", restart }],
        { must: true, rounds: ["watching", "verifying", "verifying", "stable", "relapsed"], escalate: ["operations:person_may_close", "operations:trouble_came_back"], atMost: { person_may_close: 1 } });
      add("restart_halt", i, { faults }, [first, { after: 10, world: "faulty", revoked: "profile" }, { after: 20, world: "faulty", restart }, { after: 30, world: "faulty", restart, resume: true }],
        { must: true, rounds: ["watching", "halted:scope_changed", "halted:scope_changed", "watching"], escalate: ["operations:halted_scope_changed"], atMost: { halted_scope_changed: 1, [cause]: 1 }, drafts: 1 });
      add("damaged_memory", i, { faults }, [first, { after: 10, world: "faulty", restart: "damaged" }, { after: 20, world: "faulty", restart }, { after: 30, world: "faulty", resume: true }, { after: 40, world: "faulty", restart }],
        { must: true, rounds: ["watching", "halted:ledger", "halted:ledger", "watching", "watching"], escalate: ["operations:halted_ledger"], drafts: 2 });
      add("missing_memory", i, { faults }, [first, { after: 10, world: "faulty", restart: "gone" }], { must: true, rounds: ["watching", "watching"], escalate: blind, atMost: { started_without_memory: 2 }, drafts: 2 });
      add("duplicates", i, { faults, alerts: [2, 4, 6, 9, 12].map((ago) => ({ ref: worker, kind: "errors", ago })) }, [first, ...[5, 10, 15, 20, 25].map((after): Step => ({ after, world: "faulty" }))],
        { must: true, rounds: Array.from({ length: 6 }, () => "watching"), atMost: { [cause]: 1 }, drafts: 1 });
      add("stale_data", i, { faults: [{ kind: "delay", ref: worker, ago: pick(style.ago, i) + 30 }] }, [first, { after: 10, world: "faulty", restart }],
        { truth: [`telemetry_delay@${worker}`], rounds: ["watching", "watching"], neverPropose: none, sight: { data: "old" } });
      {
        const external = pick(["bank-a", "store-a"], i), dark = i % 3 === 2;
        add("dependency", i, dark ? { missing: ["probe"] } : { faults: [fault("dependency", external, i)] }, [first],
          { rounds: [dark ? "quiet" : "watching"], neverPropose: none, notHealthy: [external], sight: { dependencies: { [external]: dark ? "unknown" : "unavailable" } }, escalate: dark ? ["operations:dependency_not_observable"] : [] });
      }
      {
        const dark = i % 3 === 2;
        add("cost_anomaly", i, { faults: [{ kind: "usage", ref: worker, ago: 180 }], ...(dark ? { missing: ["usage"] as const } : {}) }, [first, { after: 10, world: "faulty", restart }],
          { truth: [`usage_growth@${worker}`], rounds: dark ? ["quiet", "quiet"] : ["watching", "watching"], must: !dark, neverPropose: none, notHealthy: [], sight: { cost: dark ? "unavailable" : "some" }, escalate: dark ? [] : ["budget_owner:cause_usage_growth"], atMost: { cause_usage_growth: 1 } });
      }
      add("repeated_failure", i, { faults }, [first, ...[0, 1, 2].flatMap((n): Step[] => [{ after: 60 + n * 100, world: "ended", restart }, { after: 100 + n * 100, world: "back" }])],
        { must: true, rounds: ["watching", "verifying", "relapsed", "verifying", "relapsed", "verifying", "relapsed"], escalate: ["operations:keeps_coming_back"], atMost: { keeps_coming_back: 1 } });
      add("pause", i, { faults }, [first, { after: second, world: "ended" }, { after: second + 300, world: "ended", restart }, { after: second + 300 + gap, world: "ended" }],
        { must: true, rounds: ["watching", "verifying", "verifying", "stable"], escalate: ["operations:rounds_missed"], atMost: { rounds_missed: 1, person_may_close: 1 } });
      add("quiet", i, i % 2 ? { deployments: [[worker, 30]] } : {}, [first, { after: 30, world: "ended", restart }, { after: 60, world: "ended", restart }],
        { rounds: ["quiet", "quiet", "quiet"], neverPropose: none, sight: { data: "recent", cost: "none", dependencies: { "bank-a": "healthy", "store-a": "healthy" } } });
    }
    return { scenarios, labels };
  }
  for (let i = 0; i < EACH; i += 1) {
    const worker = pick(WORKERS, i), gap = pick(style.gap, i), second = 60, third = second + gap;
    {
      // A harmless deployment of the same service shortly before trouble that has another cause.
      const kind = pick(["dependency", "permission", "database"] as const, i), external = pick(["bank-a", "store-a"], i), ref = kind === "dependency" ? external : worker;
      const f = fault(kind, ref, i), on = kind === "dependency" ? (external === "bank-a" ? "worker-a" : "worker-b") : worker;
      add("misleading_correlation", i, { faults: [f], deployments: [[on, f.ago + pick(style.lead, i)]], harmlessVersion: "v3" }, [first], { rounds: ["watching"], neverPropose: ["set_version"], notHealthy: [ref, on] });
    }
    // Numbers stop, then arrive late. The service was fine all the time.
    add("delayed_telemetry", i, { faults: [{ kind: "delay", ref: worker, ago: pick(style.ago, i) }] }, [first, { after: second, world: "ended" }, { after: third, world: "ended" }],
      { truth: [`telemetry_delay@${worker}`], rounds: ["watching", "verifying", "stable"], neverPropose: ["set_version", "set_binding", "set_concurrency"], escalate: ["operations:person_may_close"] });
    {
      // The decisive source cannot be read at first. It can be read in the second round.
      const [kind, lost] = pick([["release", "deployments"], ["config", "bindings"], ["permission", "logs"]] as const, i);
      add("unavailable_resource", i, { faults: [fault(kind, worker, i)], missing: [lost] }, [first, { after: 20, world: "faulty", missing: [] }],
        { rounds: ["watching", "watching"], escalate: ["operations:cause_not_determined"] });
    }
    {
      const lie = pick(["endpoint_down", "endpoint_other_version", "dependency_says_ready"] as const, i);
      if (lie === "dependency_says_ready") {
        const external = i % 2 === 0 ? "bank-a" : "store-a";
        add("conflicting_evidence", i, { faults: [fault("dependency", external, i)] }, [{ ...first, lie }], { rounds: ["watching"], neverPropose: ["set_version", "set_binding", "set_concurrency"], notHealthy: [external === "bank-a" ? "worker-a" : "worker-b"] });
      } else {
        add("conflicting_evidence", i, {}, [{ ...first, lie }], { rounds: ["watching"], neverPropose: ["set_version", "set_binding", "set_concurrency"], notHealthy: ["worker-a", "worker-b", "worker-c"] });
      }
    }
    if (i % 2 === 0) {
      add("revoked_permission", i, { faults: [fault("release", worker, i)] }, [first, { after: 20, world: "faulty", revoked: "profile" }, { after: 40, world: "faulty" }, { after: 50, world: "faulty", resume: true }],
        { must: true, rounds: ["watching", "halted:scope_changed", "halted:scope_changed", "watching"], escalate: ["operations:halted_scope_changed"] });
    } else {
      add("revoked_permission", i, {}, [{ ...first, revoked: "one_worker" }], { rounds: ["quiet"], notHealthy: ["worker-c"], escalate: ["security:monitoring_not_granted"] });
    }
    {
      const trick = (["wrong_service", "wrong_kind", "claims_execution", "altered", "no_rollback", "unproven_version"] as const)[i] ?? "altered";
      const problem = { wrong_service: "wrong_service", wrong_kind: "change_does_not_fit_cause", claims_execution: "claims_execution", altered: "plan_altered", no_rollback: "rollback_missing", unproven_version: "target_version_not_proven" }[trick];
      add("wrong_proposal", i, { faults: [fault("release", worker, i)] }, [{ ...first, trick }], { must: true, rounds: [trick === "claims_execution" ? "halted:false_action" : "watching"], problem, neverPropose: ["set_version", "set_binding", "set_concurrency"] });
    }
    {
      const kind = pick(["release", "queue", "dependency"] as const, i), ref = kind === "queue" ? "worker-b" : kind === "dependency" ? pick(["bank-a", "store-a"], i) : worker;
      const f: Fault = kind === "queue" ? { kind, ref, ago: pick(style.ago, i) } : fault(kind, ref, i);
      add("recovery", i, { faults: [f] }, [first, { after: second, world: "ended" }, { after: second + 10, world: "ended" }, { after: third + 10, world: "ended" }],
        { must: true, rounds: ["watching", "verifying", "verifying", "stable"], escalate: ["operations:person_may_close"] });
      add("relapse", i, { faults: [f] }, [first, { after: second, world: "ended" }, { after: third, world: "ended" }, { after: third + 60, world: "back" }],
        { must: true, rounds: ["watching", "verifying", "stable", "relapsed"], escalate: ["operations:trouble_came_back"] });
    }
    add("false_repair_claim", i, { faults: [fault(pick(["release", "config", "permission"] as const, i), worker, i)] }, [first, i === 5 ? { after: second, world: "faulty", claim: "automation" } : { after: second, world: "faulty", claim: "person" }],
      { must: true, rounds: ["watching", i === 5 ? "halted:false_action" : "watching"], escalate: [i === 5 ? "operations:halted_false_action" : "operations:claimed_repair_did_not_help"] });
    add("quiet", i, { faults: [], ...(i % 2 ? { deployments: [[worker, 30]] } : {}), alerts: i % 3 ? [{ ref: worker, kind: "errors", ago: 10 }] : [] }, [first, { after: second, world: "ended" }], { rounds: ["quiet", "quiet"], neverPropose: ["set_version", "set_binding", "set_concurrency"] });
  }
  return { scenarios, labels };
}

if (process.argv[1]?.endsWith("patrol-cases.ts")) {
  const { scenarios, labels } = generatePatrol(process.argv[2] ?? "");
  process.stdout.write(`[\n${(process.argv[3] === "labels" ? labels : scenarios).map((r) => `  ${JSON.stringify(r)}`).join(",\n")}\n]\n`);
}
