// STAND-IN for Session B's step authorization (branch cf/w4-b-step-authorization), which is not in this tree yet. It
// follows the plan contract that both sessions agreed on, so that gradual traffic, rollback, `cf_plan`, `cf_validate`
// and `cf_job` can be tried through Session A's connector. A result made with it says nothing about the real policy.
import { approvalSubjectDigest, OPERATIONS } from "../../index.ts";
import type { Allowed, CredentialPort, Json, PolicyPort } from "../../index.ts";
import type { JsonObject } from "../../plans/core.ts";
import { bodyDigest, deploymentBody } from "../../release/live.ts";
import type { Serving } from "../../release/live.ts";

interface Term {
  readonly planDigest: string;
  readonly reviewer: string;
  readonly nonce: string;
  readonly expires: number;
  /** The next step that this approval allows. */
  position: number;
  withdrawn: boolean;
}

export class StepPolicy implements PolicyPort {
  readonly terms = new Map<string, Term>();
  readonly #calls = new Map<string, { term: Term; steps: readonly JsonObject[] }>();
  readonly #now: () => number;
  /** The provider's names for the versions in a traffic step. */
  readonly #native: (version: string) => string;
  halted = false;
  refused = 0;
  #count = 0;

  constructor(now: () => number, native: (version: string) => string) {
    this.#now = now;
    this.#native = native;
  }

  authorize: PolicyPort["authorize"] = async ({ context, call, operations, subject, plan }) => {
    const base = { policyRevision: context.policyRevision };
    const deny = (reason: "approval_required" | "approval_mismatch" | "scope_revoked") => {
      this.refused++;
      return { ...base, decision: "deny" as const, reason };
    };
    if (this.halted) return deny("scope_revoked");
    const ref = `authz-${++this.#count}`;
    const allow = { ...base, decision: "allow" as const, authorizationRef: ref, expiresAtMs: context.lease.expiresAtMs };
    if (subject === null) return { ...allow, operations: operations.filter((id) => OPERATIONS.get(id)?.state !== "unavailable"), maxCostUnits: 32, approval: null };
    const change = plan !== null;
    // Stopping a job needs a person too. This stands for Session B's signed stop.
    const id = String(subject.change["approvalRef"] ?? "stop-approval");
    const term = this.terms.get(id);
    if (change && (term === undefined || term.withdrawn)) return deny("approval_required");
    if (change && (term!.planDigest !== subject.change["planDigest"] || this.#now() >= term!.expires)) return deny("approval_mismatch");
    const document = plan as JsonObject | null;
    if (call.tool === "cf_rollback" && document!["version_ref"] !== call.input.versionRef) return deny("approval_mismatch");
    const steps = (document?.["steps"] ?? []) as readonly JsonObject[];
    const left = new Set(steps.slice(term?.position ?? 0).map((step) => step["operation"]));
    if (change && left.size === 0) return deny("approval_mismatch");
    const mine = operations.filter((item) => (OPERATIONS.get(item)?.mutates ? left.has(item) : OPERATIONS.get(item)?.state !== "unavailable"));
    const terms = { nonce: term?.nonce ?? "0".repeat(32), expiresAtMs: term?.expires ?? context.lease.expiresAtMs, maxCostUnits: 32, privilege: "H" as const };
    if (term !== undefined) this.#calls.set(ref, { term, steps });
    return { ...allow, operations: mine, maxCostUnits: 32, approval: { ref: id, approver: term?.reviewer ?? "operator-one", ...terms, subjectDigest: approvalSubjectDigest(subject, mine, terms) } } satisfies Allowed;
  };
  isCurrent: PolicyPort["isCurrent"] = async (_, decision) => !this.halted && this.#calls.get(decision.authorizationRef)?.term.withdrawn !== true;
  beforeChange: NonNullable<PolicyPort["beforeChange"]> = async (_, decision, change) => {
    const { term, steps } = this.#calls.get(decision.authorizationRef)!;
    const step = steps[term.position];
    const traffic = step?.["traffic"] as unknown as readonly Serving[] | null | undefined;
    const body = traffic == null ? step?.["body_digest"] : bodyDigest(deploymentBody(traffic.map((item) => ({ ...item, version: this.#native(item.version) }))) as Json);
    const exact = step !== undefined && this.#now() < term.expires && step["operation"] === change.operationId && step["state_digest"] === change.observedDigest && body === change.bodyDigest;
    if (exact) term.position++;
    else this.refused++;
    return exact;
  };
}

export const oneToken = (token: string): CredentialPort => ({ headersFor: async () => ({ authorization: `Bearer ${token}` }) });
