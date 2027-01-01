import { SignalError, digest } from "../metrics/basics.ts";
import type { HealthVerdict } from "../metrics/health.ts";
import type { CaseFile } from "./case.ts";
import { releaseVersion, type Cause } from "./causes.ts";
import { deploymentOf, type Snapshot } from "./observe.ts";
import { symptoms } from "./symptoms.ts";

/** The declared state of one service, as the project's reviewed configuration records it. */
export interface DeclaredService {
  readonly ref: string;
  readonly version: string;
  readonly previousVersion: string | null;
  readonly bindings: Readonly<Record<string, string>>;
  readonly consumerConcurrency: number | null;
  readonly maxConsumerConcurrency: number | null;
}

/** A change to declared state. The list is closed. None of these can touch DNS, policy, secrets, data or accounts. */
export type Change =
  | { readonly kind: "set_version"; readonly ref: string; readonly from: string; readonly to: string }
  | { readonly kind: "set_binding"; readonly ref: string; readonly name: string; readonly from: string | null; readonly to: string }
  | { readonly kind: "set_concurrency"; readonly ref: string; readonly from: number; readonly to: number };

export interface RemediationPlan {
  readonly case: string;
  readonly cause: Cause | "undetermined";
  readonly change: Change | null;
  /** Why there is no change to propose. */
  readonly withheld: string | null;
  readonly baseline: string;
  readonly steps: readonly string[];
  readonly tests: readonly string[];
  readonly rollback: readonly string[];
  readonly owner: string;
  readonly risk: "none" | "low" | "high";
  readonly approvals: readonly string[];
  readonly executed: false;
  readonly digest: string;
}

const LADDER: Readonly<Record<Cause | "undetermined", { readonly steps: readonly string[]; readonly withheld: string | null }>> = {
  release: { steps: ["confirm_error_share_by_version", "review_rollback_compatibility", "return_to_previous_version", "observe_two_windows"], withheld: "no_compatible_previous_version" },
  configuration_mismatch: { steps: ["compare_declared_and_actual_settings", "restore_declared_value", "observe_two_windows"], withheld: "declared_value_unknown" },
  permission_failure: { steps: ["ask_account_owner_to_review_permission_change", "observe_two_windows"], withheld: "account_security_is_for_people" },
  dependency_outage: { steps: ["confirm_with_dependency_owner", "wait_for_recovery", "observe_two_windows"], withheld: "no_change_here_would_help" },
  queue_congestion: { steps: ["check_downstream_capacity", "raise_consumer_concurrency", "observe_two_windows"], withheld: "concurrency_limit_reached_or_unknown" },
  database_errors: { steps: ["read_database_status", "review_recent_migrations", "observe_two_windows"], withheld: "database_changes_are_for_people" },
  usage_growth: { steps: ["ask_owner_whether_demand_is_expected", "review_limits_and_budget"], withheld: "owner_decides_on_limits" },
  security_activity: { steps: ["compare_redacted_rule_and_route_counts", "check_request_volume_and_false_blocks", "ask_security_owner_to_review"], withheld: "security_owner_reviews_evidence" },
  telemetry_delay: { steps: ["read_same_window_again_later"], withheld: "nothing_to_repair" },
  undetermined: { steps: ["collect_missing_evidence", "review_competing_explanations"], withheld: "cause_not_determined" },
};

/** More concurrency needs a fresh backlog, a sound consumer, and no competing monitored use of the queue. */
export function queueChangeHold(snapshot: Snapshot, ref: string): "shared_queue" | "queue_consumer_evidence_incomplete" | null {
  const facts = snapshot.services.get(ref);
  const queue = facts?.spec.kind === "worker" ? facts.spec.policy.queue : null;
  if (!queue || !facts) return "queue_consumer_evidence_incomplete";
  if ([...snapshot.services].some(([name, { spec }]) => name !== ref && spec.kind === "worker" && spec.policy.queue?.ref === queue.ref)) return "shared_queue";
  const checks = facts.verdict.checks;
  if (!checks.some((c) => c.name === "queue" && c.result === "degraded") ||
    !["availability", "probe"].every((name) => checks.some((c) => c.name === name && c.result === "ok")) ||
    checks.some((c) => c.name.startsWith("dependency:") && c.result !== "ok")) return "queue_consumer_evidence_incomplete";
  return null;
}

function proposeChange(file: CaseFile, snapshot: Snapshot, declared: DeclaredService | undefined, release: string | null): Change | null {
  const leading = file.diagnosis.leading;
  if (!leading || !declared || declared.ref !== leading.ref) return null;
  const { ref } = declared;
  const facts = snapshot.services.get(ref);
  if (leading.cause === "release") {
    if (!release || !declared.previousVersion || declared.previousVersion === release) return null;
    return { kind: "set_version", ref, from: release, to: declared.previousVersion };
  }
  if (leading.cause === "configuration_mismatch") {
    const checks = facts?.verdict.checks ?? [];
    const binding = checks.find((c) => c.name === "bindings" && c.result === "mismatch");
    if (binding) {
      const missing = binding.evidence["missing"], wrong = binding.evidence["wrongTarget"];
      const name = String(missing ?? wrong ?? "").split(",")[0] ?? "";
      const to = Object.hasOwn(declared.bindings, name) ? declared.bindings[name] : undefined;
      return to ? { kind: "set_binding", ref, name, from: missing ? null : "other", to } : null;
    }
    const active = deploymentOf(facts)?.deployments[0]?.versions[0]?.version;
    return active && active !== declared.version ? { kind: "set_version", ref, from: active, to: declared.version } : null;
  }
  if (leading.cause === "queue_congestion") {
    const { consumerConcurrency: now, maxConsumerConcurrency: most } = declared;
    return now !== null && most !== null && now < most ? { kind: "set_concurrency", ref, from: now, to: Math.min(most, now * 2) } : null;
  }
  return null;
}

/** A plan is a proposal. It has no way to run, and `executed` cannot be anything but false. */
export function planRemediation(file: CaseFile, fingerprint: string, snapshot: Snapshot, declared: ReadonlyMap<string, DeclaredService>, owner: string): RemediationPlan {
  const leading = file.diagnosis.leading;
  const cause = leading?.cause ?? "undetermined";
  const mine = leading ? declared.get(leading.ref) : undefined;
  const release = leading?.cause === "release" ? releaseVersion(snapshot, leading.ref, file.symptoms) : null;
  const queueHold = leading?.cause === "queue_congestion" ? queueChangeHold(snapshot, leading.ref) : null;
  const change = queueHold === null ? proposeChange(file, snapshot, mine, release) : null;
  const { steps, withheld } = LADDER[cause];
  const body = {
    case: fingerprint, cause, change, withheld: change ? null : cause === "release" && release === null ? "release_revision_unconfirmed" : queueHold ?? withheld,
    baseline: digest(mine ?? null), steps: queueHold === null ? steps : ["verify_queue_consumer_inventory", "check_downstream_capacity", "observe_two_windows"],
    tests: change ? ["declared_state_validates", "fixture_reproduces_symptom", "simulation_removes_symptom", "no_other_service_changes"] : [],
    rollback: change ? [`restore_${change.kind.slice(4)}_to_recorded_value`, "observe_two_windows"] : [],
    owner, risk: change === null ? "none" : change.kind === "set_concurrency" ? "low" : "high",
    approvals: change ? ["independent_code_review", "passing_ci", "separate_execution_decision_by_a_person"] : [],
    executed: false,
  } as const;
  return { ...body, digest: digest(body) };
}

/** Applies a change to a copy of the declared state. It is refused if the state is not the one the plan was made for. */
export function applyToDeclared(plan: RemediationPlan, declared: ReadonlyMap<string, DeclaredService>): Map<string, DeclaredService> {
  const { change } = plan;
  if (!change) throw new SignalError("invalid", "plan_has_no_change");
  const old = declared.get(change.ref);
  if (!old || digest(old) !== plan.baseline) throw new SignalError("conflict", "baseline_changed");
  const next: DeclaredService = change.kind === "set_version" ? { ...old, version: change.to }
    : change.kind === "set_binding" ? { ...old, bindings: { ...old.bindings, [change.name]: change.to } }
      : { ...old, consumerConcurrency: change.to };
  return new Map([...declared, [change.ref, next]]);
}

export type ChangeProblem = "version_unknown" | "binding_not_declared" | "concurrency_above_limit" | "nothing_changes" | "baseline_changed";

/** Static checks before any simulation. */
export function validateChange(plan: RemediationPlan, declared: ReadonlyMap<string, DeclaredService>, versions: ReadonlySet<string>): ChangeProblem[] {
  const { change } = plan;
  if (!change) return ["nothing_changes"];
  const old = declared.get(change.ref);
  if (!old || digest(old) !== plan.baseline) return ["baseline_changed"];
  const problems: ChangeProblem[] = [];
  if (change.from === change.to) problems.push("nothing_changes");
  if (change.kind === "set_version" && !versions.has(change.to)) problems.push("version_unknown");
  if (change.kind === "set_binding" && old.bindings[change.name] !== change.to) problems.push("binding_not_declared");
  if (change.kind === "set_concurrency" && change.to > (old.maxConsumerConcurrency ?? 0)) problems.push("concurrency_above_limit");
  return problems;
}

export type Recovery = "recovered" | "not_recovered" | "unconfirmed";

export interface RecoveryCheck {
  readonly result: Recovery;
  readonly reasons: readonly string[];
  readonly simulated: boolean;
}

/** The part of the snapshot before a change that a comparison needs. */
export interface Baseline extends Pick<Snapshot, "project" | "env" | "window"> {
  readonly services: ReadonlyMap<string, { readonly verdict: { readonly state: HealthVerdict["state"] } }>;
}

/**
 * Compares a later snapshot with the case. Recovery needs a full window after the change, a healthy verdict for each
 * affected service, and an observer other than the one who acted. Anything missing leaves it unconfirmed.
 */
export function verifyRecovery(
  file: CaseFile, before: Baseline, after: Snapshot, changedAt: number,
  who: { readonly actor: string; readonly observer: string }, simulated: boolean,
): RecoveryCheck {
  const done = (result: Recovery, reasons: readonly string[]): RecoveryCheck => ({ result, reasons, simulated });
  if (who.actor === who.observer) return done("unconfirmed", ["observer_is_actor"]);
  if (after.window.from < changedAt) return done("unconfirmed", ["window_starts_before_change"]);
  if (after.project !== before.project || after.env !== before.env || after.window.to - after.window.from !== before.window.to - before.window.from) return done("unconfirmed", ["windows_not_comparable"]);
  const verdicts = file.refs.map((ref): [string, HealthVerdict | undefined] => [ref, after.services.get(ref)?.verdict]);
  // The day-long error budget still contains the incident, so that check alone does not deny a recovery.
  const well = (v: HealthVerdict | undefined): boolean => v !== undefined && (v.state === "healthy" || (v.reasons.length > 0 && v.reasons.every((r) => r.startsWith("error_budget:"))));
  const bad = verdicts.filter(([, v]) => v && !well(v) && v.state !== "unknown");
  if (bad.length) return done("not_recovered", bad.map(([ref, v]) => `${ref}:${v?.state ?? ""}`));
  const open = verdicts.filter(([, v]) => !well(v));
  if (open.length) return done("unconfirmed", open.map(([ref]) => `${ref}:unknown`));
  // Health policies do not cover usage, and a verdict can be good again for another reason. So each symptom is looked up.
  const still = symptoms(after).filter((s) => file.symptoms.some((x) => x.ref === s.ref && x.kind === s.kind) && !(s.kind === "usage_spike" && (after.services.get(s.ref)?.usageAnomalies?.found.at(-1)?.to ?? 0) <= changedAt));
  if (still.length) return done("not_recovered", still.map((s) => `${s.ref}:${s.kind}`));
  const unread = file.symptoms.filter((s) => s.kind === "usage_spike" && !(after.services.get(s.ref)?.usageAnomalies?.undecided === 0));
  if (unread.length) return done("unconfirmed", unread.map((s) => `${s.ref}:usage_unknown`));
  // New trouble elsewhere is not a recovery.
  const fresh = [...after.services].filter(([ref, f]) => !file.refs.includes(ref) && !well(f.verdict) && before.services.get(ref)?.verdict.state === "healthy");
  if (fresh.length) return done("not_recovered", fresh.map(([ref]) => `${ref}:newly_affected`));
  return done("recovered", []);
}
