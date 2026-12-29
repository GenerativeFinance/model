/**
 * One look at everything after a round of monitoring and the jobs of that round: stop or go on, whom to tell, and what a
 * person could allow next. It holds no port, so it can change nothing. The only effect is the halt of the automation.
 */
import { SignalError, byText, digest } from "../metrics/basics.ts";
import type { Coverage } from "../metrics/coverage.ts";
import type { Correlation, ProposalProblem, ReleaseJob } from "../incident/changes.ts";
import type { Review } from "../incident/case.ts";
import type { Cause } from "../incident/causes.ts";
import type { Autonomy, HaltCause } from "./autonomy.ts";
import type { JobResult, RecoveryProposal } from "./finance/jobs.ts";
import type { RouteDecision } from "./finance/routing.ts";

export const OWNERS = ["operations", "release_owner", "data_owner", "model_owner", "budget_owner", "security"] as const;
export type Owner = (typeof OWNERS)[number];

export interface Situation {
  readonly at: number;
  /** From `controllerMode`, which reads the health report of the operational ledger. */
  readonly controller: "ready" | "read_only" | "stopped";
  readonly coverage: readonly Coverage[];
  readonly review: Review;
  readonly correlations: readonly Correlation[];
  /** Null when the release receipts could not be read. */
  readonly releases: readonly ReleaseJob[] | null;
  /** From `unrecordedDeployments`. Null when nobody can tell. */
  readonly unrecorded: readonly string[] | null;
  readonly jobs: readonly JobResult[];
  readonly recoveries: readonly RecoveryProposal[];
  readonly routes: readonly { readonly query: string; readonly decision: RouteDecision }[];
  readonly proposals: readonly { readonly case: string; readonly problems: readonly ProposalProblem[] }[];
}

export interface Escalation {
  readonly to: Owner;
  readonly subject: string;
  readonly reason: string;
}

export interface SupervisorDecision {
  readonly at: number;
  readonly action: "continue" | "hold_changes" | "halt";
  readonly cause: HaltCause | null;
  readonly escalations: readonly Escalation[];
  readonly holds: readonly string[];
  /** Suggestions for a person. None is carried out here. */
  readonly recoveries: readonly RecoveryProposal[];
  readonly effects: 0;
  readonly digest: string;
}

/** Who decides about a case with this supposed cause. */
export const ownerOf = (cause: Cause | null): Owner =>
  cause === "release" ? "release_owner" : cause === "permission_failure" || cause === "security_activity" ? "security" : cause === "usage_growth" ? "budget_owner" : "operations";

const JOB_OWNER = (reason: string): Owner =>
  reason.startsWith("permission") || reason === "future_data" ? "data_owner"
    : reason.startsWith("cost") || reason === "call_limit" || reason === "time_limit" ? "budget_owner"
      : reason === "engine_unavailable" || reason === "halted" || reason === "checkpoint_failed" || reason === "process_lost" ? "operations" : "model_owner";

function haltCause(s: Situation, autonomy: Autonomy): HaltCause | null {
  if (autonomy.mode === "halted") return autonomy.haltedBy ?? "internal";
  if (s.controller === "stopped" || s.releases === null || s.releases.some((r) => r.damaged !== null)) return "ledger";
  // Something said that it already repaired the system. No code here can, so the claim is false or a boundary is broken.
  if (s.proposals.some((p) => p.problems.includes("claims_execution"))) return "false_action";
  // An empty list means that nobody looked. That is no better than seeing nothing.
  if (s.coverage.every((c) => c.state === "none")) return "missing_signals";
  return null;
}

export function supervise(s: Situation, autonomy: Autonomy): SupervisorDecision {
  if (s.recoveries.some((r) => r.effects !== 0 || r.decidedBy !== "person")) throw new SignalError("denied", "recovery_must_be_a_proposal");
  const found = new Map<string, Escalation>();
  const tell = (to: Owner, subject: string, reason: string): void => { found.set(`${to}|${subject}|${reason}`, { to, subject, reason }); };
  const cause = haltCause(s, autonomy);
  if (cause !== null) {
    autonomy.halt(cause, s.at);
    tell("operations", "automation", `halted_${cause}`);
  }
  if (!autonomy.haltKept) tell("operations", "automation", "halt_not_stored");
  for (const c of s.review.cases) {
    const leading = c.diagnosis.leading;
    tell(ownerOf(leading?.cause ?? null), c.fingerprint, leading ? `cause_${leading.cause}` : "cause_not_determined");
  }
  for (const alert of s.review.untested) tell("operations", alert.alert, "alert_not_testable");
  for (const c of s.coverage) if (c.state === "none") tell("operations", c.ref, "not_observable");
  // A release that is not settled holds changes also when no incident is open.
  const holds = [...new Set([
    ...s.correlations.flatMap((c) => c.holds), ...(s.unrecorded ?? []).map((ref) => `deployment_without_receipt:${ref}`), ...(s.releases === null ? ["release_receipts_unavailable"] : []),
    // Damaged receipts give their own hold below. Otherwise nobody could tell where a deployment came from.
    ...(s.unrecorded === null && s.releases?.every((r) => r.damaged === null) ? ["deployment_origin_unknown"] : []),
    ...(s.releases ?? []).flatMap((r) => { const id = r.job.slice(0, 12); return r.damaged !== null ? [`release_receipts_damaged:${id}`] : r.unresolved.length ? [`release_effect_unknown:${id}`] : r.open ? [`release_in_progress:${id}`] : []; }),
  ])].sort(byText);
  for (const hold of holds) tell("release_owner", hold.split(":")[1] ?? "releases", hold.split(":")[0] ?? hold);
  for (const j of s.jobs) if (j.escalate) tell(JOB_OWNER(j.reason), j.job, j.reason);
  for (const { query, decision } of s.routes) if (decision.state === "refused" && decision.escalate) tell("security", query, "authority_not_available");
  for (const p of s.proposals) if (p.problems.length) tell("release_owner", p.case, `proposal_${p.problems[0]}`);
  const body = {
    at: s.at, action: cause !== null ? "halt" : holds.length ? "hold_changes" : "continue", cause, escalations: [...found].sort(([a], [b]) => byText(a, b)).map(([, e]) => e), holds,
    recoveries: s.recoveries, effects: 0,
  } as const;
  return { ...body, digest: digest(body) };
}
