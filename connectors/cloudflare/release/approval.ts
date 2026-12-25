// Checks that a person's approval covers exactly this plan, here and now. Session B owns identities, keys and issuing.
import { closed, integer, literal, orNull, alias, sha, text, time, Refusal } from "../plans/core.ts";
import type { ChangePlan } from "../plans/plan.ts";
import type { Capability } from "../plans/catalogue.ts";

export interface Approval {
  readonly contract: "gefi.cloudflare.approval.d1";
  readonly approvalId: string;
  readonly planDigest: string;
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
  contract: literal("gefi.cloudflare.approval.d1"), approvalId: alias, planDigest: sha, artifactDigest: orNull(sha),
  project: alias, environment: literal("dev", "staging", "prod"), account: alias, capability: literal("D", "H", "X"),
  maxCostMicrousd: integer(0, 1_000_000_000_000), recovers: orNull(sha), epoch: integer(1, 1_000_000_000),
  nonce: text(/^[0-9a-f]{32}$/), issuedAt: time, expiresAt: time,
});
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
  if (approval.artifactDigest !== plan.artifactDigest) return "approval_other_artifact";
  if (approval.project !== plan.project) return "approval_other_project";
  if (approval.environment !== plan.environment) return "approval_other_environment";
  if (approval.account !== plan.account) return "approval_other_account";
  // Exactly the needed class. A stronger approval was given for something else.
  if (approval.capability !== plan.approval.capability) return "capability_differs";
  if (!signed.capabilities.includes(approval.capability)) return "approver_lacks_capability";
  if (plan.cost.estimatedMicrousd === null || plan.cost.estimatedMicrousd > approval.maxCostMicrousd) return "cost_not_approved";
  if (approval.expiresAt <= approval.issuedAt || Date.parse(approval.expiresAt) - Date.parse(approval.issuedAt) > LONGEST_MS) return "approval_lives_too_long";
  if (now < approval.issuedAt || approval.issuedAt < plan.createdAt) return "approval_not_yet_valid";
  return liveProblem(approval, authority, now) ?? approval;
}

/** What can change after an approval was accepted. The engine asks again before every single command. */
export function liveProblem(approval: Pick<Approval, "approvalId" | "epoch" | "expiresAt">, authority: Authority, now: string): string | null {
  if (now >= approval.expiresAt) return "approval_expired";
  if (approval.epoch !== authority.epoch()) return "approval_epoch_stale";
  return authority.revoked(approval.approvalId) ? "approval_revoked" : null;
}
