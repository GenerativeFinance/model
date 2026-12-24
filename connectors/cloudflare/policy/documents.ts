/** Plans, approvals and requests. Session D owns plans; this is the shape that the policy checks until #71 exists. */
import type { Json } from "./canonical.ts";
import { KINDS, OPERATIONS } from "./operations.ts";
import { PRINCIPAL, REF } from "../identity/profile.ts";
import { closed, DIGEST, ENV, int, NAME, NONCE, nullable, type Of, oneOf, seconds, text, time } from "./shape.ts";
import { Denied } from "./reasons.ts";

const OPERATION = oneOf(...OPERATIONS);
const KIND = oneOf(...KINDS);
const COST = int(0, 1_000_000_000);

const PLAN = closed({
  contract: oneOf("gefi.cloudflare.plan.v1"),
  project: NAME,
  environment: ENV,
  profile_digest: DIGEST,
  operation: OPERATION,
  kind: KIND,
  ref: REF,
  resource_key: DIGEST,
  base_state_digest: DIGEST,
  desired_state_digest: DIGEST,
  artifact_digest: nullable(DIGEST),
  max_cost_microusd: COST,
  created_at: time,
  expires_at: time,
});
export type Plan = Of<typeof PLAN>;

const APPROVAL = closed({
  contract: oneOf("gefi.cloudflare.approval.v1"),
  approval_id: NAME,
  nonce: NONCE,
  principal: PRINCIPAL,
  task: NAME,
  project: NAME,
  environment: ENV,
  profile_digest: DIGEST,
  operation: OPERATION,
  resource_key: DIGEST,
  expected_state_digest: DIGEST,
  plan_digest: DIGEST,
  artifact_digest: nullable(DIGEST),
  max_cost_microusd: COST,
  policy_epoch: int(1, 1_000_000_000),
  issued_at: time,
  expires_at: time,
});
export type Approval = Of<typeof APPROVAL>;

const COMMON = {
  contract: oneOf("gefi.cloudflare.request.v1"),
  request_id: text(/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/),
  profile: NAME,
  environment: ENV,
  operation: OPERATION,
  kind: KIND,
  ref: REF,
  deadline_ms: int(1, 30_000),
};
const READ = closed({ ...COMMON, limit: int(1, 100), cursor: nullable(text(/^[A-Za-z0-9_-]{1,512}$/, "cursor_invalid")) });
const CHANGE = closed({ ...COMMON, plan_digest: DIGEST, approval_id: nullable(NAME), idempotency_key: NONCE });
export type ReadRequest = Of<typeof READ>;
export type ChangeRequest = Of<typeof CHANGE>;
export type Request = ReadRequest | ChangeRequest;

export const MAX_APPROVAL_SECONDS = 3600;
export const MAX_PLAN_SECONDS = 86_400;

export function parsePlan(value: unknown): Plan {
  let plan: Plan;
  try {
    plan = PLAN(value);
  } catch {
    throw new Denied("plan_mismatch");
  }
  const length = seconds(plan.expires_at) - seconds(plan.created_at);
  if (length <= 0 || length > MAX_PLAN_SECONDS) throw new Denied("plan_expired");
  return plan;
}

export function parseApproval(value: Json): Approval {
  let approval: Approval;
  try {
    approval = APPROVAL(value);
  } catch {
    throw new Denied("approval_malformed");
  }
  const length = seconds(approval.expires_at) - seconds(approval.issued_at);
  if (length <= 0 || length > MAX_APPROVAL_SECONDS) throw new Denied("approval_expired");
  return approval;
}

export function parseRequest(value: Json): Request {
  try {
    return typeof value === "object" && value !== null && Object.hasOwn(value, "plan_digest") ? CHANGE(value) : READ(value);
  } catch (error) {
    if (error instanceof Denied && (error.code === "resource_unknown" || error.code === "cursor_invalid")) throw error;
    throw new Denied("request_malformed");
  }
}
export const isChangeRequest = (r: Request): r is ChangeRequest => "plan_digest" in r;
