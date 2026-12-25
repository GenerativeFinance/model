/**
 * What the connector needs from its host and from the other sessions.
 *
 * B supplies policy, redactor, journal and credentials. C, D and E supply tool handlers. F supplies a mock transport and
 * the MCP projection. Every port may be missing; the connector then refuses the call (see `transport/defaults.ts`).
 */
import type { Json } from "./canonical.ts";
import type { RecoveryEvidence, ReleasePlan, StepAction, StepReceipt } from "./change.ts";
import type { HostContext, ResourceBinding } from "./context.ts";
import type { Coverage } from "./envelope.ts";
import type { ErrorCode, Reason } from "./errors.ts";
import type { Page } from "./primitives.ts";
import type { Privilege, ToolCall, ToolData, ToolInput, ToolName } from "./tools.ts";

// Policy (B) ---------------------------------------------------------------------------------------------------------

export interface AuthorizationRequest {
  readonly context: HostContext;
  readonly call: ToolCall;
  readonly privilege: Privilege;
  /** Registered operations this call could use. A decision may narrow the list and never extend it. */
  readonly operations: readonly string[];
  readonly targets: readonly ResourceBinding[];
  /** What an approval for this call has to cover. Null for calls that need no approval. */
  readonly subject: ApprovalSubject | null;
  /** The plan that the request names, checked against its digest. Null for tools without a plan. */
  readonly plan: Json | null;
}
/** One change, just before it is sent. */
export interface PendingChange {
  readonly operationId: string;
  readonly target: ResourceBinding;
  /** Digest of the present state, as the handler computed it from a read in this call. */
  readonly observedDigest: string;
  /** Digest of what will be sent, or null when there is no body. */
  readonly bodyDigest: string | null;
  /** Set for a plan with steps. The connector has already compared all of it with the plan. */
  readonly step?: {
    readonly id: string;
    readonly index: number;
    readonly action: StepAction;
    readonly requestDigest: string;
    /** The one state in which this step may start. */
    readonly expectedStateDigest: string;
  };
}

/** Everything a human approval is bound to. `approvalSubjectDigest` gives its identity. */
export interface ApprovalSubject {
  readonly tool: ToolName;
  readonly actor: string;
  readonly project: string;
  readonly profile: string;
  readonly env: string;
  /** Digests and handles from the request that name the exact change. */
  readonly change: Readonly<Record<string, string>>;
}

export interface Approval {
  readonly ref: string;
  readonly approver: string;
  readonly privilege: Privilege;
  /** Digest over the subject, the operations, the nonce, the expiry and the cost limit. */
  readonly subjectDigest: string;
  readonly nonce: string;
  readonly expiresAtMs: number;
  readonly maxCostUnits: number;
}

export interface Allowed {
  readonly decision: "allow";
  readonly policyRevision: string;
  readonly authorizationRef: string;
  readonly operations: readonly string[];
  readonly expiresAtMs: number;
  readonly maxCostUnits: number;
  readonly approval: Approval | null;
}
export interface Refused {
  readonly decision: "deny";
  readonly policyRevision: string;
  readonly reason: Extract<
    Reason,
    "policy_denied" | "scope_revoked" | "approval_required" | "approval_mismatch" | "capability_missing" | "profile_mismatch"
  >;
}
export interface PolicyPort {
  authorize(request: AuthorizationRequest, signal: AbortSignal): Promise<Allowed | Refused>;
  /** Asked again right before every provider request. False means that the authorization was withdrawn. */
  isCurrent(context: HostContext, decision: Allowed): Promise<boolean>;
  /**
   * Compare the present state with the plan. Asked once per change, directly before it is sent. Anything but true
   * refuses the change as stale. A policy without this method cannot allow changes at all.
   */
  beforeChange?(context: HostContext, decision: Allowed, change: PendingChange): Promise<boolean>;
}

// Audit and redaction (B) --------------------------------------------------------------------------------------------

export interface AuditRecord {
  readonly phase: "decision" | "outcome";
  readonly at: string;
  readonly requestId: string | null;
  readonly tool: ToolName | null;
  readonly actor: string | null;
  readonly project: string | null;
  readonly env: string | null;
  readonly decision: "allow" | "deny";
  readonly outcome: "started" | "ok" | "partial" | ErrorCode;
  readonly reason: Reason | null;
  readonly operations: readonly string[];
  readonly targets: readonly string[];
  readonly policyRevision: string | null;
  readonly authorizationRef: string | null;
  readonly approvalRef: string | null;
  readonly planDigest: string | null;
  readonly requestDigest: string | null;
  readonly responseDigest: string | null;
  readonly costUnits: number;
  readonly integration: Integration;
  /** What a release with steps did. Only in the outcome record of such a release. */
  readonly release?: RecoveryEvidence;
  /** Status and numeric error codes of a request that the provider refused. Its text is never kept. */
  readonly provider?: ProviderFault;
}
export interface ProviderFault {
  readonly status: number;
  readonly codes: readonly number[];
}
export interface JournalPort {
  /** Resolve only when the record is durable. Returns its public identifier. */
  append(record: AuditRecord): Promise<{ readonly auditId: string }>;
}
export interface RedactorPort {
  /** Return the same shape with sensitive text removed. The result is validated again afterwards. */
  redact(data: Json, about: { readonly tool: ToolName; readonly privilege: Privilege }): Promise<Json>;
}

// Money and replay ---------------------------------------------------------------------------------------------------

export interface BudgetPort {
  /** Reserve before any work. Null means that the project or account has nothing left. */
  reserve(context: HostContext, maxCostUnits: number): Promise<{ readonly id: string } | null>;
  settle(reservation: { readonly id: string }, usedCostUnits: number): Promise<void>;
}
export type ReplayState =
  | { readonly state: "new" }
  | { readonly state: "running" | "unknown" | "conflict" }
  | { readonly state: "done"; readonly response: Json };
export interface ReplayPort {
  /** Atomically claim `key`. The same key with another digest is a conflict. */
  claim(key: string, requestDigest: string): Promise<ReplayState>;
  /** `released` is allowed only when the provider certainly did nothing. */
  finish(key: string, outcome: { readonly state: "done"; readonly response: Json } | { readonly state: "unknown" | "released" }): Promise<void>;
}
/** Stored plans (D). */
export interface PlanPort {
  /** The plan's content without its own digest field, or null. The connector checks it against `planDigest`. */
  get(context: HostContext, planDigest: string): Promise<Json | null>;
}
export interface ArtifactPort {
  /** Store data that is too large to return, readable by this project only. */
  put(context: HostContext, data: string): Promise<{ readonly ref: string }>;
}

// Provider -----------------------------------------------------------------------------------------------------------

export type Integration = "mock" | "live";
export type Audience = "rest" | "graphql" | "r2-s3" | "wrangler";

/** A finished request without credentials. Only the credential port adds those, and only on the way out. */
export interface ProviderRequest {
  readonly operationId: string;
  readonly audience: Audience;
  readonly method: string;
  readonly url: string;
  readonly headers: Readonly<Record<string, string>>;
  readonly body: Uint8Array | null;
}
export interface ProviderResponse {
  readonly status: number;
  readonly headers: Readonly<Record<string, string>>;
  readonly body: AsyncIterable<Uint8Array>;
}
export interface TransportPort {
  readonly integration: Integration;
  /** Send once. Never follow a redirect, retry, or read the body ahead of the consumer. */
  send(request: ProviderRequest, signal: AbortSignal): Promise<ProviderResponse>;
}
export interface CredentialPort {
  /** Headers for this one request. For R2 this is where the signature is made, so no secret enters the connector. */
  headersFor(
    context: HostContext,
    need: { readonly request: ProviderRequest; readonly permission: string },
    signal: AbortSignal,
  ): Promise<Readonly<Record<string, string>>>;
}
/** Read-only evidence from a finished Wrangler run. The connector never starts Wrangler. */
export interface ReleaseEvidencePort {
  read(context: HostContext, evidenceDigest: string, signal: AbortSignal): Promise<string>;
}

/** Checks a Worker from outside, on an address that the host knows. It is needed for a plan with health steps. */
export interface HealthPort {
  /** Anything but `healthy` ends the release. `version` is the version that must answer. */
  verify(
    context: HostContext,
    about: { readonly target: ResourceBinding; readonly check: string; readonly version: string; readonly artifactDigest: string },
    signal: AbortSignal,
  ): Promise<"healthy" | "unhealthy" | "unknown">;
}

export interface Clock {
  now(): number;
  /** Call back once after `ms`. Returns a function that cancels it. */
  after(ms: number, callback: () => void): () => void;
  /** Uniform in [0, 1). */
  random(): number;
}

// Handlers (C, D, E) -------------------------------------------------------------------------------------------------

/** Values for the variable parts of one operation. Account, zone and resource identifiers always come from `target`. */
export interface OperationInput {
  readonly target: ResourceBinding;
  readonly path?: Readonly<Record<string, string>>;
  readonly query?: Readonly<Record<string, string | number | boolean>>;
  readonly body?: Json;
}
export interface ChangeInput extends OperationInput {
  /** See `PendingChange`. The state must have been read in this call, after any earlier change. */
  readonly observedDigest: string;
}
export interface OperationAnswer {
  /** The provider's `result`, taken out of its envelope. The handler checks its shape; it is untrusted data. */
  readonly value: Json;
  readonly revision: string | null;
  /** What is missing from `value`. Copy these into the answer's coverage. */
  readonly gaps: readonly string[];
}
export interface PagedAnswer<T> {
  readonly items: readonly T[];
  readonly coverage: Coverage;
}
export interface GatewayPort {
  read(operationId: string, input: OperationInput): Promise<OperationAnswer>;
  /** Collect up to `page.limit` items. `project` returns null to leave an item out. */
  list<T>(
    operationId: string,
    input: OperationInput,
    page: Page,
    project: (item: Json) => { readonly key: string; readonly value: T } | null,
  ): Promise<PagedAnswer<T>>;
  /** Sent at most once per idempotency key, operation and target. Never retried. */
  mutate(operationId: string, input: ChangeInput): Promise<OperationAnswer>;
}
/**
 * Runs the steps of an approved release, each one once and in their order. A handler cannot choose an operation, a version
 * or a share of traffic: all of that comes from the plan.
 */
export interface ReleasePort {
  readonly plan: ReleasePlan;
  /** What may run now. Null when the release has ended. After a failed check this is the rollback, if the plan has one. */
  readonly next: string | null;
  /** `upload` is the body of `workers.versions.create` and goes with the upload step only. */
  run(stepId: string, upload?: Json): Promise<StepReceipt>;
  readonly evidence: RecoveryEvidence;
}
export interface HandlerScope {
  readonly context: HostContext;
  readonly targets: readonly ResourceBinding[];
  /** The checked plan. Null for tools without one. */
  readonly plan: Json | null;
  readonly authorization: Allowed;
  readonly gateway: GatewayPort;
  /** Set only for `cf_deploy` with a plan that has steps. `gateway.mutate` is refused then. */
  readonly release?: ReleasePort;
  readonly signal: AbortSignal;
  readonly clock: Clock;
  /** Page through a list that is already in memory. `revision` identifies its contents; a change makes cursors stale. */
  slice<T>(items: readonly T[], page: Page, revision: string): PagedAnswer<T>;
  /** The caller's resource with this handle, in the request's profile and environment. */
  resolve(ref: string): ResourceBinding | undefined;
  /** The caller's resource that the provider calls `nativeId`. Use it to turn provider lists into handles. */
  find(kind: ResourceBinding["kind"], nativeId: string, near: ResourceBinding): ResourceBinding | undefined;
}
export interface HandlerAnswer<T extends ToolName> {
  readonly data: ToolData<T>;
  readonly coverage?: Coverage;
  readonly evidence?: readonly string[];
  readonly revision?: string | null;
}
export type ToolHandler<T extends ToolName> = (input: ToolInput<T>, scope: HandlerScope) => Promise<HandlerAnswer<T>>;
export type ToolHandlers = { readonly [T in ToolName]?: ToolHandler<T> };

export interface Ports {
  readonly policy?: PolicyPort;
  readonly journal?: JournalPort;
  readonly redactor?: RedactorPort;
  readonly budget?: BudgetPort;
  readonly replay?: ReplayPort;
  readonly plans?: PlanPort;
  readonly artifacts?: ArtifactPort;
  readonly transport?: TransportPort;
  readonly credentials?: CredentialPort;
  readonly releaseEvidence?: ReleaseEvidencePort;
  readonly health?: HealthPort;
  readonly handlers?: ToolHandlers;
}
