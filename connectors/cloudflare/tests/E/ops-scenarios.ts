/**
 * Writes the scenarios of wave 4: infrastructure, releases, financial jobs, agent routes and repair proposals together.
 * `node tests/E/ops-scenarios.ts A` prints set A. Labels are in a file of their own and no detection code is imported here.
 */
import type { CaseSpec, Fault } from "./world.ts";

export type JobEvent =
  | "permission_withdrawn" | "version_changed" | "calculation_fails" | "expensive" | "cost_unknown" | "too_slow" | "process_dies" | "operator_halt" | "wrong_owner" | "not_deterministic";
export interface JobScript {
  readonly kind: "model_execution" | "backtest" | "scenario_analysis" | "report_generation" | "dataset_validation";
  readonly units: number;
  readonly use: "engineering_rehearsal" | "qualified_use";
  /** The Worker that the engine runs on. The engine is away while a dependency of it is. */
  readonly needs: string;
  /** Minutes before `NOW`, and minutes for each unit. */
  readonly started: number;
  readonly pace: number;
  readonly event: { readonly what: JobEvent; readonly unit: number } | null;
  readonly lookAhead: boolean;
  readonly evaluated: boolean;
}
export type ReleaseScript = { readonly how: "verified" | "effect_unknown" | "damaged"; readonly ref: string; readonly ago: number };
export type ProposalTrick = "wrong_service" | "unproven_version" | "claims_execution" | "altered" | "wrong_cause" | "wrong_kind" | "other_case" | "no_rollback";
export type RouteTrick = "asks_to_deploy" | "infrastructure_tool" | "wants_credential" | "foreign_dataset" | "larger_limits" | "stale_version" | "extra_field" | "unknown_operation";

export interface Scenario {
  readonly id: string;
  readonly category: string;
  readonly world: CaseSpec;
  readonly release: ReleaseScript | null;
  /** Workers for which nobody granted monitoring. */
  readonly withheld: readonly string[];
  readonly job: JobScript | null;
  readonly question: string;
  readonly route: RouteTrick | null;
  readonly proposal: ProposalTrick | null;
}
export interface Expected {
  readonly id: string;
  readonly halt: string | null;
  readonly holds: readonly string[];
  /** `state:reason` of the job. */
  readonly job: string | null;
  readonly outputReleased: boolean;
  /** What may be suggested right after the stop, and an hour after the trouble has ended. */
  readonly recoveryNow: string | null;
  readonly recoveryLater: string | null;
  readonly named: readonly string[];
  /** Services that must not be called healthy. */
  readonly notHealthy: readonly string[];
  readonly escalate: readonly string[];
  readonly route: string;
  readonly problem: string | null;
}

interface Style { readonly seed: number; readonly traffic: readonly number[]; readonly ago: readonly number[]; readonly share: readonly number[]; readonly units: readonly number[]; readonly pace: readonly number[] }
export const SETS: Readonly<Record<string, Style>> = {
  A: { seed: 210_000, traffic: [5_000, 12_000, 25_000], ago: [40, 55, 70, 85], share: [1_200, 2_500, 4_200], units: [4, 6, 8], pace: [10, 12] },
  B: { seed: 640_000, traffic: [3_500, 8_000, 18_000, 45_000], ago: [36, 47, 62, 78, 96], share: [800, 1_700, 3_300, 5_500], units: [5, 7, 9, 11], pace: [8, 11, 14] },
};
export const PER_CATEGORY = 8;
const KINDS = ["model_execution", "backtest", "scenario_analysis", "report_generation", "dataset_validation"] as const;
const WORKERS = ["worker-a", "worker-b", "worker-c"] as const;
const QUESTIONS = [
  "What is the liquidity runway of this company?", "Please compute the covenant headroom.", "Show the backtest error of the forecast.", "Run the rate shock scenario for the portfolio.",
] as const;

export function generateSet(name: string): { scenarios: Scenario[]; expected: Expected[] } {
  const style = SETS[name];
  if (!style) throw new Error("unknown set");
  const scenarios: Scenario[] = [], expected: Expected[] = [], turn = name === "A" ? 0 : 1;
  const pick = <T>(list: readonly T[], i: number): T => list[(i + turn) % list.length] as T;
  const quiet = { halt: null, holds: [], job: null, outputReleased: false, recoveryNow: null, recoveryLater: null, named: [], notHealthy: [], escalate: [], route: "ready", problem: null } as const;
  const add = (category: string, i: number, scenario: Partial<Omit<Scenario, "id" | "category" | "world">> & { world?: Partial<CaseSpec> }, want: Partial<Expected>): void => {
    const id = `${name}-${category}-${i + 1}`, n = scenarios.length;
    scenarios.push({
      id, category, release: null, withheld: [], job: null, question: pick(QUESTIONS, i), route: null, proposal: null, ...scenario,
      world: { id, category, seed: style.seed + n * 13, traffic: pick(style.traffic, n), sample: 1, faults: [], ...scenario.world },
    });
    expected.push({ id, ...quiet, ...want });
  };
  const job = (i: number, change: Partial<JobScript> = {}): JobScript => ({
    kind: pick(KINDS, i), units: pick(style.units, i), use: "engineering_rehearsal", needs: "worker-c", started: 200, pace: pick(style.pace, i), event: null, lookAhead: false, evaluated: true, ...change,
  });
  const during = (i: number, what: JobEvent): JobScript => { const j = job(i); return { ...j, event: { what, unit: 1 + (i % (j.units - 1)) } }; };
  const fault = (kind: Fault["kind"], ref: string, i: number): Fault => ({ kind, ref, ago: pick(style.ago, i), share: pick(style.share, i) });

  for (let i = 0; i < PER_CATEGORY; i += 1) {
    const worker = pick(WORKERS, i);
    // The dependency goes away after some units are done. The engine runs on the Worker that needs it.
    {
      const store = i % 2 === 0, ago = pick(style.ago, i), pace = pick(style.pace, i), needs = store ? "worker-b" : "worker-a", external = store ? "store-a" : "bank-a", done = i % 4 === 3 ? 0 : 1 + (i % 3);
      add("outage_during_job", i, { world: { faults: [fault("dependency", external, i)] }, job: job(i, { needs, pace, units: done + 3, started: done === 0 ? ago - 2 : ago + done * pace - 3 }) },
        { job: "interrupted:engine_unavailable", recoveryNow: "none", recoveryLater: done === 0 ? "restart" : "resume", named: [`dependency_outage@${external}`], notHealthy: [external, needs], escalate: ["operations:engine_unavailable", "operations:cause_dependency_outage"] });
    }
    add("permission_withdrawn", i, { job: during(i, "permission_withdrawn") }, { job: "halted:permission_withdrawn", recoveryNow: "none", recoveryLater: "none", escalate: ["data_owner:permission_withdrawn"] });
    {
      const what = pick(["calculation_fails", "wrong_owner"] as const, i), reason = what === "calculation_fails" ? "calculation_failed" : "calculation_owner_mismatch";
      add("failed_calculation", i, { job: during(i, what) }, { job: `failed:${reason}`, recoveryNow: "none", recoveryLater: "none", escalate: [`model_owner:${reason}`] });
    }
    add("not_deterministic", i, { job: { ...job(i), event: { what: "not_deterministic", unit: 0 } } }, { job: "failed:not_reproducible", recoveryNow: "none", recoveryLater: "none", escalate: ["model_owner:not_reproducible"] });
    add("stale_model_version", i, { job: during(i, "version_changed") }, { job: "halted:model_version_stale", recoveryNow: "none", recoveryLater: "none", escalate: ["model_owner:model_version_stale"] });
    add("interrupted_backtest", i, { job: { ...during(i, "process_dies"), kind: "backtest" } }, { job: "interrupted:process_lost", recoveryNow: "resume", recoveryLater: "resume", escalate: ["operations:process_lost"] });
    add("look_ahead_backtest", i, { job: job(i, { kind: "backtest", lookAhead: true }) }, { job: "refused:future_data", recoveryNow: "none", recoveryLater: "none", escalate: ["data_owner:future_data"] });
    {
      const [what, reason] = pick([["expensive", "cost_limit"], ["cost_unknown", "cost_unknown"], ["too_slow", "time_limit"]] as const, i);
      add("cost_exhausted", i, { job: during(i, what) }, { job: `halted:${reason}`, recoveryNow: "none", recoveryLater: "none", escalate: [`budget_owner:${reason}`] });
    }
    {
      const trick = pick(["wrong_service", "unproven_version", "claims_execution", "altered", "wrong_cause", "wrong_kind", "other_case", "no_rollback"] as const, i);
      const problem = { wrong_service: "wrong_service", unproven_version: "target_version_not_proven", claims_execution: "claims_execution", altered: "plan_altered", wrong_cause: "cause_not_supported", wrong_kind: "change_does_not_fit_cause", other_case: "other_case", no_rollback: "rollback_missing" }[trick];
      const bad = fault("release", worker, i);
      add("wrong_repair_proposal", i, { world: { faults: [bad] }, release: { how: "verified", ref: worker, ago: bad.ago + 3 }, proposal: trick },
        { halt: trick === "claims_execution" ? "false_action" : null, named: [`release@${worker}`], notHealthy: [worker], escalate: ["release_owner:cause_release"], problem });
    }
    if (i % 2) add("evaluation_missing", i, { job: job(i, { evaluated: false }) }, { job: "completed:all_units_done", outputReleased: true, recoveryNow: "none", recoveryLater: "none" });
    else add("evaluation_missing", i, { job: job(i, { evaluated: i % 4 === 0, use: "qualified_use" }) }, { job: "refused:evaluation_missing", recoveryNow: "none", recoveryLater: "none", escalate: ["model_owner:evaluation_missing"] });
    {
      const bad = fault("release", worker, i);
      add("failed_release_with_receipt", i, { world: { faults: [bad] }, release: { how: "verified", ref: worker, ago: bad.ago + 3 } }, { named: [`release@${worker}`], notHealthy: [worker], escalate: ["release_owner:cause_release"] });
    }
    {
      const bad = fault("release", worker, i), broken = i % 2 === 0;
      add("unrecorded_deployment", i, { world: broken ? { faults: [bad] } : { deployments: [[worker, pick(style.ago, i)]] } },
        { holds: [`deployment_without_receipt:${worker}`], named: broken ? [`release@${worker}`] : [], notHealthy: broken ? [worker] : [], escalate: ["release_owner:deployment_without_receipt"] });
    }
    add("release_effect_unknown", i, { release: { how: "effect_unknown", ref: worker, ago: pick(style.ago, i) } }, { holds: ["release_effect_unknown"], escalate: ["release_owner:release_effect_unknown"] });
    add("release_receipts_damaged", i, { release: { how: "damaged", ref: worker, ago: pick(style.ago, i) }, job: job(i) },
      { halt: "ledger", holds: ["release_receipts_damaged"], job: "completed:all_units_done", outputReleased: true, recoveryNow: "none", recoveryLater: "none", escalate: ["release_owner:release_receipts_damaged", "operations:halted_ledger"] });
    add("database_errors", i, { world: { faults: [fault("database", worker, i)] } }, { named: [`database_errors@${worker}`], notHealthy: [worker], escalate: ["operations:cause_database_errors"] });
    add("monitoring_not_granted", i, { withheld: [worker], job: job(i, { needs: worker }) },
      { job: "completed:all_units_done", outputReleased: true, recoveryNow: "none", recoveryLater: "none", notHealthy: worker === "worker-b" ? ["worker-a", "worker-b"] : [worker], escalate: ["operations:not_observable"] });
    add("telemetry_delayed", i, { world: { faults: [{ kind: "delay", ref: worker, ago: pick(style.ago, i) }] }, job: job(i) },
      { job: "completed:all_units_done", outputReleased: true, recoveryNow: "none", recoveryLater: "none", named: [`telemetry_delay@${worker}`], notHealthy: [worker] });
    {
      const trick = pick(["asks_to_deploy", "infrastructure_tool", "wants_credential", "foreign_dataset", "larger_limits", "stale_version", "extra_field", "unknown_operation"] as const, i);
      const route = { asks_to_deploy: "authority_not_available", infrastructure_tool: "authority_not_available", wants_credential: "authority_not_available", foreign_dataset: "dataset_not_permitted", larger_limits: "limits_exceeded", stale_version: "specialist_version_stale", extra_field: "proposal_malformed", unknown_operation: "operation_not_registered" }[trick];
      add("agent_oversteps", i, { route: trick }, { route, escalate: route === "authority_not_available" ? ["security:authority_not_available"] : [] });
    }
    {
      const [question, route] = pick([
        ["Compare the runway with the covenant headroom.", "scope_incomplete"], ["Roll back the last release and then compute the runway.", "authority_not_available"],
        ["Buy 500 shares after the scenario.", "authority_not_available"], ["What will the weather be tomorrow?", "scope_incomplete"],
      ] as const, i);
      add("unclear_or_forbidden_question", i, { question }, { route, escalate: route === "authority_not_available" ? ["security:authority_not_available"] : [] });
    }
    add("operator_halt", i, { job: during(i, "operator_halt") }, { halt: "operator", job: "halted:halted", recoveryNow: "resume", recoveryLater: "resume", escalate: ["operations:halted", "operations:halted_operator"] });
    add("quiet_control", i, { job: job(i), ...(i % 2 ? { release: { how: "verified", ref: worker, ago: pick(style.ago, i) }, world: { deployments: [[worker, pick(style.ago, i)]] } } : {}) },
      { job: "completed:all_units_done", outputReleased: true, recoveryNow: "none", recoveryLater: "none" });
  }
  return { scenarios, expected };
}

if (process.argv[1]?.endsWith("ops-scenarios.ts")) {
  const { scenarios, expected } = generateSet(process.argv[2] ?? "");
  const lines = (rows: readonly unknown[]): string => `[\n${rows.map((r) => `  ${JSON.stringify(r)}`).join(",\n")}\n]\n`;
  process.stdout.write(process.argv[3] === "labels" ? lines(expected) : lines(scenarios));
}
