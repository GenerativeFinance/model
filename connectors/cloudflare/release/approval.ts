// Checks that a person's approval covers exactly one change of this plan, here and now. Every change needs its own (model#59). Session B owns identities, keys and issuing.
import { closed, integer, literal, orNull, alias, ref, sha, text, time, Refusal } from "../plans/core.ts";
import type { ChangePlan, PlannedChange } from "../plans/plan.ts";
import type { Capability } from "../plans/catalogue.ts";

export interface Approval {
  readonly contract: "gefi.cloudflare.approval.d2";
  readonly approvalId: string;
  /** The whole plan, so an approval for one Worker of a release says nothing about another release. */
  readonly planDigest: string;
  /** The one resource, and what happens to it. */
  readonly target: string;
  readonly operation: string;
  readonly baseDigest: string | null;
  readonly desiredDigest: string;
  readonly artifactDigest: string | null;
  readonly project: string;
  readonly environment: string;
  readonly account: string;
  readonly capability: Capability;
  readonly maxCostMicrousd: number;
  /** The failed or halted job that this plan recovers from. Naming it hands the environment over. */
  readonly recovers: string | null;
  readonly epoch: number;
  readonly nonce: string;
  readonly issuedAt: string;
  readonly expiresAt: string;
}
export interface Verified {
  readonly principal: string;
  readonly kind: "human" | "service" | "model";
  readonly capabilities: readonly Capability[];
  readonly payload: unknown;
}

export interface Authority {
  /** Who signed, from the host's own records. Null when the signature or the key is not valid. */
  verify(envelope: unknown): Verified | null;
  revoked(approvalId: string): boolean;
  epoch(): number;
  /** Null while work may go on, otherwise the reason to stop. */
  halted(): string | null;
}

const SHAPE = closed({
  contract: literal("gefi.cloudflare.approval.d2"), approvalId: alias, planDigest: sha, target: ref, operation: text(/^[a-z0-9_]{1,40}\.[a-zA-Z]{1,40}$/),
  baseDigest: orNull(sha), desiredDigest: sha, artifactDigest: orNull(sha),
  project: alias, environment: literal("dev", "staging", "prod"), account: alias, capability: literal("D", "H", "X"),
  maxCostMicrousd: integer(0, 1_000_000_000_000), recovers: orNull(sha), epoch: integer(1, 1_000_000_000),
  nonce: text(/^[0-9a-f]{32}$/), issuedAt: time, expiresAt: time,
});
/** Kind and action, as the reviewer reads them. */
export const operationOf = (change: PlannedChange): string => `${change.kind}.${change.action}`;
const LONGEST_MS = 3_600_000;

/** The approval, or the one reason why it does not count. The reasons are fixed codes, so a refusal repeats no input. */
export function checkApproval(envelope: unknown, plan: ChangePlan, authority: Authority, now: string): Approval | string {
  const signed = authority.verify(envelope);
  if (signed === null) return "signature_invalid";
  if (signed.kind !== "human") return "approver_not_human";
  if (signed.principal === plan.actor) return "self_approval";
  try {
    SHAPE(signed.payload, "approval");
  } catch (error) {
    if (error instanceof Refusal) return "approval_malformed";
    throw error;
  }
  const approval = signed.payload as Approval;
  if (approval.planDigest !== plan.planDigest) return "approval_other_plan";
  const change = plan.changes.find((item) => item.ref === approval.target);
  if (change === undefined) return "approval_other_target";
  if (approval.operation !== operationOf(change)) return "approval_other_operation";
  if (approval.baseDigest !== (change.expected?.digest ?? null)) return "approval_other_base";
  if (approval.desiredDigest !== change.desiredDigest) return "approval_other_desired_state";
  if (approval.artifactDigest !== plan.artifactDigest) return "approval_other_artifact";
  if (approval.project !== plan.project) return "approval_other_project";
  if (approval.environment !== plan.environment) return "approval_other_environment";
  if (approval.account !== plan.account) return "approval_other_account";
  // Exactly the needed class. A stronger approval was given for something else.
  if (approval.capability !== change.capability) return "capability_differs";
  if (!signed.capabilities.includes(approval.capability)) return "approver_lacks_capability";
  if (change.estimate === null || change.estimate.microusd > approval.maxCostMicrousd) return "cost_not_approved";
  if (approval.expiresAt <= approval.issuedAt || Date.parse(approval.expiresAt) - Date.parse(approval.issuedAt) > LONGEST_MS) return "approval_lives_too_long";
  if (now < approval.issuedAt || approval.issuedAt < plan.createdAt) return "approval_not_yet_valid";
  return liveProblem(approval, authority, now) ?? approval;
}

/** What can change after an approval was accepted. The engine asks again before every single command. */
export function liveProblem(approval: Pick<Approval, "approvalId" | "epoch" | "expiresAt">, authority: Authority, now: string): string | null {
  if (authority.revoked(approval.approvalId)) return "approval_revoked";
  if (approval.epoch !== authority.epoch()) return "approval_epoch_stale";
  return now >= approval.expiresAt ? "approval_expired" : null;
}
