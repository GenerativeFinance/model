import { SignalError } from "./basics.ts";

export type TargetKind = "worker" | "queue" | "database" | "zone" | "account";

/** One resource the principal may read. `providerId` goes only into provider calls, never into a result. */
export interface Target {
  readonly ref: string;
  readonly kind: TargetKind;
  readonly providerId: string;
  /** Provider ID of the account, or of the zone for a zone target. */
  readonly parentId: string;
}

export type Grant = "analytics" | "queues" | "deployments" | "security" | "billing" | "logs" | "audit" | "account_totals";

/** Built by the host from the authenticated session. Nothing in a request or a model answer can supply one. */
export interface Scope {
  readonly project: string;
  readonly env: "dev" | "staging" | "prod";
  readonly principal: string;
  readonly policyRevision: string;
  readonly revoked: boolean;
  readonly grants: ReadonlySet<Grant>;
  readonly targets: ReadonlyMap<string, Target>;
  /** Signals granted for single resources. When it is there, a grant has to be in both places. */
  readonly signals?: ReadonlyMap<string, ReadonlySet<Grant>>;
}

export function permits(scope: Scope, ref: string, grant: Grant): boolean {
  return scope.targets.has(ref) && scope.grants.has(grant) && (scope.signals === undefined || scope.signals.get(ref)?.has(grant) === true);
}

/** Runs before any lookup or call. A foreign reference and an unknown one give the same answer. */
export function authorize(scope: Scope, ref: string, grant: Grant): Target {
  if (scope.revoked) throw new SignalError("denied", "profile_revoked");
  const target = scope.targets.get(ref);
  if (target === undefined) throw new SignalError("denied", "ref_not_in_scope");
  if (!permits(scope, ref, grant)) throw new SignalError("denied", "grant_missing");
  return target;
}
