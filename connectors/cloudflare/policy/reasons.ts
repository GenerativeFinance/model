/** Every refusal has a registered code. A code is safe to log: it never carries request, provider or secret text. */
export const REASONS = {
  // documents and identities
  document_malformed: "The document is not in its closed schema.",
  identifier_malformed: "An identifier has characters or a length that its kind does not allow.",
  request_malformed: "The request is not in its closed schema.",
  context_not_host_made: "The caller context was not created by the host.",
  // signatures
  signature_invalid: "The signature does not match a known key.",
  signer_role_denied: "The signer does not hold the role that this document needs.",
  role_separation_violated: "One identity holds roles that must be separate.",
  // profiles
  profile_unknown: "The caller has no active profile of this name and environment.",
  profile_conflict: "The profile contradicts another one or an earlier version.",
  profile_expired: "The profile is outside its validity period.",
  profile_revoked: "The profile was revoked.",
  principal_denied: "The caller is not listed for this project.",
  principal_revoked: "The caller was revoked.",
  // resources and operations
  resource_unknown: "The reference does not name a resource of this project.",
  resource_read_only: "The project may read this resource but not change it.",
  operation_unregistered: "This operation is not registered for this kind of resource.",
  operation_denied: "The profile, the caller or the current phase does not allow this operation.",
  sensitive_view_denied: "The caller lacks the explicit grant for sensitive data.",
  // plans and approvals
  plan_unknown: "No plan has this digest.",
  plan_mismatch: "The plan differs from the request, the profile or the approval.",
  plan_expired: "The plan is outside its validity period.",
  state_changed: "The resource is no longer in the state that the plan was made for.",
  approval_required: "A change needs its own approval by a person.",
  approval_malformed: "The approval is not in its closed schema.",
  approval_mismatch: "The approval is for something else.",
  approval_expired: "The approval is outside its validity period.",
  approval_consumed: "The approval was already used.",
  approval_revoked: "The approval was revoked.",
  approval_conflict: "An approval with this identity or nonce exists.",
  reviewer_denied: "The signer may not approve for this project.",
  epoch_stale: "The document belongs to an earlier policy epoch.",
  // budgets, repeats and concurrency
  budget_exhausted: "The project has used its calls or its cost for the day.",
  cost_exceeded: "The operation may cost more than its profile or approval allows.",
  idempotency_conflict: "The key was used for a different request.",
  resource_busy: "Another change to this resource is open or has an unknown result.",
  // releases and their steps
  steps_invalid: "The steps of the plan do not form one permitted sequence.",
  step_mismatch: "This is not the next approved step.",
  observation_missing: "The policy itself has not seen the present state in this call.",
  release_mismatch: "The plans and approvals do not form one complete release.",
  release_not_reserved: "A release of several resources must be reserved as a whole first.",
  release_stopped: "The release was stopped. Its remaining steps are refused.",
  dependency_incomplete: "A part of the release that must come first is not complete.",
  environment_busy: "Another release holds this environment.",
  recovery_incomplete: "The release does not repair every resource that the stopped one left unfinished.",
  cursor_invalid: "The cursor was changed, belongs to someone else, or is out of date.",
  // credentials
  credential_unavailable: "The vault has no usable credential for this role.",
  credential_mismatch: "The credential belongs to another project, account, zone, role or type.",
  credential_inactive: "The credential is disabled, expired or not yet valid.",
  credential_revoked: "The credential was withdrawn.",
  credential_changed: "The credential was rotated while the operation was being prepared.",
  permission_missing: "The credential is not known to hold the permission that this operation needs.",
  permission_excessive: "The credential holds a permission that its role must not have.",
  snapshot_stale: "The observation is too old to say anything about today.",
  // running and recording
  halted: "All work is stopped until an operator resumes it.",
  halt_release_invalid: "The release does not name the current halt.",
  clock_moved_backwards: "The clock does not fit the last recorded decision or the time that has passed.",
  attempt_unknown: "There is no such attempt in this state.",
  settle_time_not_reached: "The provider may still apply the change. Ask again later.",
  integrity_failed: "Stored records do not match their digests, schema or noted head.",
  restore_target_exists: "A restore never overwrites.",
  backup_invalid: "The backup differs from its manifest or from what was noted.",
  register_required: "A restore needs the withdrawal register and its noted head.",
  internal: "The operation failed for a reason that is not shown.",
} as const;

export type Reason = keyof typeof REASONS;

export class Denied extends Error {
  readonly code: Reason;
  constructor(code: Reason) {
    super(REASONS[code]);
    this.name = "Denied";
    this.code = code;
    this.stack = `Denied: ${code}`; // A stack can show argument text in some runtimes and loggers.
  }
}

/** The code of a refusal. Anything else is `internal`, whatever its message says. */
export function codeOf(error: unknown): Reason {
  return error instanceof Denied ? error.code : "internal";
}
