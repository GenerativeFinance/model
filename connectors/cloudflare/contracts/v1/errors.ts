/** Error codes and the only messages a caller may see. Provider text never reaches a result. */

export const ERROR_CODES = [
  "invalid",
  "denied",
  "unavailable",
  "rate_limited",
  "stale",
  "conflict",
  "partial",
  "timeout",
  "unknown_effect",
  "internal",
] as const;
export type ErrorCode = (typeof ERROR_CODES)[number];

/** Reason → [code, message]. A reason that is not listed here cannot be raised. */
export const REASONS = {
  request_malformed: ["invalid", "The request does not match the tool's schema."],
  request_too_large: ["invalid", "The request is too large."],
  unknown_tool: ["invalid", "There is no such tool."],
  unsupported_version: ["invalid", "This contract version is not supported."],
  unsupported_operation: ["invalid", "This combination of tool, kind, view or action is not supported."],
  cursor_invalid: ["invalid", "The cursor is not valid for this request."],
  cursor_expired: ["stale", "The cursor has expired. Start again without a cursor."],
  context_untrusted: ["denied", "The host did not supply an authenticated context."],
  context_expired: ["denied", "The caller's lease has expired."],
  profile_mismatch: ["denied", "The profile or environment is not assigned to this caller."],
  resource_not_assigned: ["denied", "The resource is not assigned to this caller."],
  capability_missing: ["denied", "The caller lacks the capability this operation needs."],
  policy_denied: ["denied", "Policy refused this request."],
  scope_revoked: ["denied", "The authorization was withdrawn."],
  approval_required: ["denied", "This operation needs a new human approval."],
  approval_mismatch: ["denied", "The approval does not cover this exact operation."],
  operation_disabled: ["denied", "This operation is not enabled."],
  remote_disabled: ["denied", "Remote calls are disabled in this version."],
  budget_exhausted: ["denied", "The project or account budget is used up."],
  provider_unauthenticated: ["denied", "Cloudflare did not accept the credential."],
  provider_forbidden: ["denied", "Cloudflare refused access to this resource."],
  dependency_missing: ["unavailable", "A component this operation needs is not configured."],
  dependency_failed: ["unavailable", "A component this operation needs has failed."],
  audit_failed: ["unavailable", "The audit record could not be written."],
  provider_unavailable: ["unavailable", "Cloudflare did not answer correctly."],
  provider_rejected: ["unavailable", "Cloudflare reported that the request failed."],
  provider_not_found: ["unavailable", "Cloudflare has no such resource, or hides it."],
  provider_schema_changed: ["unavailable", "Cloudflare's answer no longer matches the reviewed schema."],
  provider_version_unsupported: ["unavailable", "The pinned Cloudflare API version is not supported."],
  response_too_large: ["unavailable", "The answer is larger than allowed."],
  response_interrupted: ["unavailable", "Cloudflare's answer was cut off."],
  operation_quarantined: ["unavailable", "The operation changed upstream and awaits review."],
  rate_limited: ["rate_limited", "The rate limit for requests to Cloudflare is reached."],
  connector_busy: ["rate_limited", "The connector is handling too many requests."],
  state_not_read: ["conflict", "The present state was not read before the change."],
  plan_changed: ["stale", "The plan is unknown or differs from its digest."],
  source_changed: ["stale", "The resource changed since the given revision."],
  idempotency_conflict: ["conflict", "This idempotency key was used for another request."],
  in_progress: ["conflict", "The same change is already running."],
  provider_conflict: ["conflict", "Cloudflare reports a conflicting change."],
  coverage_incomplete: ["partial", "Some of the data could not be read."],
  deadline_exceeded: ["timeout", "The deadline passed."],
  cancelled: ["timeout", "The caller cancelled the request."],
  mutation_outcome_unknown: ["unknown_effect", "The change may have happened. Check its state before trying again."],
  output_invalid: ["internal", "A component returned data that breaks its contract."],
  output_unsafe: ["internal", "The result held data that must not leave the connector."],
  internal: ["internal", "The connector failed."],
} as const satisfies Record<string, readonly [ErrorCode, string]>;
export type Reason = keyof typeof REASONS;

export const isReason = (value: string): value is Reason => Object.hasOwn(REASONS, value);

const RETRYABLE: ReadonlySet<Reason> = new Set<Reason>([
  "rate_limited",
  "connector_busy",
  "provider_unavailable",
  "response_interrupted",
  "dependency_failed",
  "audit_failed",
  "deadline_exceeded",
  "in_progress",
]);

/** `internal` detail stays in the process. It is never copied into a result or a journal record. */
export class ConnectorError extends Error {
  override readonly name = "ConnectorError";
  readonly reason: Reason;
  readonly code: ErrorCode;
  readonly retryAfterMs: number | undefined;
  /** For the audit record: status and numeric codes of the provider's refusal, never its text. */
  readonly provider: { readonly status: number; readonly codes: readonly number[] } | undefined;

  constructor(
    reason: Reason,
    options: { retryAfterMs?: number | undefined; cause?: unknown; provider?: { readonly status: number; readonly codes: readonly number[] } | undefined } = {},
  ) {
    super(REASONS[reason][1], options.cause === undefined ? undefined : { cause: options.cause });
    this.reason = reason;
    this.code = REASONS[reason][0];
    this.retryAfterMs = options.retryAfterMs;
    this.provider = options.provider ?? (options.cause instanceof ConnectorError ? options.cause.provider : undefined);
  }

  get retryable(): boolean {
    return RETRYABLE.has(this.reason);
  }
}

export const refuse = (reason: Reason): never => {
  throw new ConnectorError(reason);
};
