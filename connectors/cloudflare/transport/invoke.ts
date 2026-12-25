/**
 * One tool call from request to result. Each step can only narrow what the next one may do, every step that is missing
 * a dependency refuses, and nothing reaches the provider before the audit record of the decision is durable.
 */
import { randomBytes } from "node:crypto";
import { approvalSubjectDigest, covers } from "../contracts/v1/approval.ts";
import { canonical, digest, plainCopy } from "../contracts/v1/canonical.ts";
import type { Json } from "../contracts/v1/canonical.ts";
import { isHostContext } from "../contracts/v1/context.ts";
import type { HostContext, ResourceBinding } from "../contracts/v1/context.ts";
import { answerSchema, CONTRACT, MAX_INLINE_BYTES } from "../contracts/v1/envelope.ts";
import type { Answer, Coverage, FailureResult, Result } from "../contracts/v1/envelope.ts";
import { ConnectorError, REASONS } from "../contracts/v1/errors.ts";
import type { Reason } from "../contracts/v1/errors.ts";
import type {
  Allowed, ApprovalSubject, AuditRecord, Clock, HandlerAnswer, HandlerScope, Ports, Refused, ToolHandler,
} from "../contracts/v1/ports.ts";
import { isToolName, MAX_DEADLINE_MS, TOOLS } from "../contracts/v1/tools.ts";
import type { Privilege, ToolCall, ToolName } from "../contracts/v1/tools.ts";
import { API_VERSION, OPERATIONS, REGISTRY_DIGEST } from "../registry/registry.ts";
import { refsOf, tupleOf } from "../registry/tuples.ts";
import { Deadline, systemClock, timestamp } from "./clock.ts";
import { CursorSealer } from "./cursor.ts";
import { Gateway } from "./gateway.ts";
import { assertSafe } from "./guard.ts";
import { BUILT_IN } from "./handlers.ts";
import { RateAccountant } from "./ratelimit.ts";
import { checkRelease, ReleaseRunner } from "./release.ts";
import { RemoteReads } from "./remote.ts";
import { releasePlanOf } from "../contracts/v1/change.ts";

export const MAX_REQUEST_BYTES = 64 * 1024;
/** Time kept for writing the outcome after the caller's deadline. */
const CLOSING_MS = 2_000;

export interface ConnectorConfig {
  readonly clock?: Clock;
  readonly rates?: RateAccountant;
  /** 32 bytes shared by all processes that must accept each other's cursors. Random when absent. */
  readonly cursorKey?: Uint8Array;
  /** Operations held back by default that this host has reviewed and turned on. Never enables an unavailable one. */
  readonly enabledOperations?: readonly string[];
  /** Operations blocked by schema drift. */
  readonly quarantined?: ReadonlySet<string>;
  /**
   * The transport for read-only requests to the real API. It must also be passed as `ports.transport`. Without it every
   * transport that is not a mock is refused.
   */
  readonly remote?: RemoteReads;
}
export type Invoke = (context: HostContext, request: unknown, ports?: Ports, signal?: AbortSignal) => Promise<Result>;

/** The characters that `Text` refuses. */
const HIDDEN = /[\p{Cc}\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]/gu;
const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const NO_COVERAGE: Coverage = { complete: true, gaps: [], nextCursor: null };
const asError = (error: unknown, reason: Reason): ConnectorError =>
  error instanceof ConnectorError ? error : new ConnectorError(reason, { cause: error });

function freeze<T extends Json>(value: T): T {
  if (typeof value === "object" && value !== null) {
    Object.values(value).forEach(freeze);
    Object.freeze(value);
  }
  return value;
}
/**
 * Replace characters that hide or reorder text with U+FFFD. Whoever can name a resource could otherwise make every read
 * of it fail the output schema.
 */
function visible(value: Json): Json {
  if (typeof value === "string") return value.toWellFormed().replace(HIDDEN, "\ufffd");
  if (Array.isArray(value)) return value.map(visible);
  if (typeof value !== "object" || value === null) return value;
  return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, visible(item)]));
}

/** Resources by kind and provider identifier. A host context is frozen, so the index can be kept as long as the context. */
const indexes = new WeakMap<HostContext, ReadonlyMap<string, readonly ResourceBinding[]>>();
function byIdentity(context: HostContext) {
  let index = indexes.get(context);
  if (!index) indexes.set(context, (index = Map.groupBy(context.resources, (r) => `${r.kind}\n${r.nativeId}`)));
  return index;
}

function parseCall(request: unknown): ToolCall {
  let copy: Json;
  let size: number;
  try {
    copy = plainCopy(request);
    size = Buffer.byteLength(JSON.stringify(copy));
  } catch (error) {
    throw new ConnectorError("request_malformed", { cause: error });
  }
  if (size > MAX_REQUEST_BYTES) throw new ConnectorError("request_too_large");
  // Any extra field is refused. This includes attempts to send a context, a credential or an approval decision.
  if (!isRecord(copy) || Object.keys(copy).sort().join() !== "input,tool") throw new ConnectorError("request_malformed");
  const { tool, input } = copy;
  if (!isToolName(tool)) throw new ConnectorError("unknown_tool");
  if (isRecord(input) && input["version"] !== 1) throw new ConnectorError("unsupported_version");
  const parsed = TOOLS[tool].input.safeParse(input);
  if (!parsed.success) throw new ConnectorError("request_malformed");
  return { tool, input: parsed.data } as ToolCall;
}

/** What an approval has to name. Null when the call changes nothing. */
function subjectOf(call: ToolCall, context: HostContext, privilege: Privilege): ApprovalSubject | null {
  const approvable = privilege === "D" || privilege === "H" || privilege === "X";
  if (!approvable) return null;
  const named = ["planDigest", "bundleDigest", "versionRef", "jobRef", "timelineDigest", "idempotencyKey", "approvalRef"];
  const input = call.input as Readonly<Record<string, unknown>>;
  const change = Object.fromEntries(named.flatMap((name) => (typeof input[name] === "string" ? [[name, input[name]]] : [])));
  if (call.tool === "cf_incident") change["findings"] = digest([...call.input.findingRefs].sort());
  return {
    tool: call.tool, actor: context.principal.alias, project: context.project, profile: call.input.profile, env: call.input.env, change,
  };
}

function checkDecision(
  decision: Allowed | Refused,
  { context, now, privilege, operations, subject }: {
    context: HostContext; now: number; privilege: Privilege; operations: readonly string[]; subject: ApprovalSubject | null;
  },
): Allowed {
  if (decision?.decision === "deny") throw new ConnectorError(decision.reason);
  if (decision?.decision !== "allow" || !Array.isArray(decision.operations)) throw new ConnectorError("dependency_failed");
  if (decision.policyRevision !== context.policyRevision) throw new ConnectorError("scope_revoked");
  if (decision.operations.some((id) => !operations.includes(id))) throw new ConnectorError("dependency_failed");
  if (!Number.isSafeInteger(decision.maxCostUnits) || decision.maxCostUnits < 0) throw new ConnectorError("dependency_failed");
  if (!(decision.expiresAtMs > now)) throw new ConnectorError("scope_revoked");
  const needed = decision.operations.flatMap((id) => (OPERATIONS.get(id)?.mutates ? [OPERATIONS.get(id)!.privilege] : []));
  if (!needed.every((each) => context.capabilities.some((held) => covers(held, each)))) throw new ConnectorError("capability_missing");
  if (!subject) return decision;
  const { approval } = decision;
  if (!approval) throw new ConnectorError("approval_required");
  const exact =
    // Stopping a job has no approval handle in its request. Policy then names the approval itself.
    approval.ref === (subject.change["approvalRef"] ?? approval.ref) &&
    approval.approver !== context.principal.alias &&
    approval.nonce.length >= 16 &&
    approval.expiresAtMs > now &&
    approval.maxCostUnits >= decision.maxCostUnits &&
    covers(approval.privilege, privilege) &&
    // A deletion needs an approval for a deletion. Reads that go with a change need none.
    decision.operations.filter((id) => OPERATIONS.get(id)?.mutates !== false).every((id) => covers(approval.privilege, OPERATIONS.get(id)?.privilege ?? "X")) &&
    approval.subjectDigest === approvalSubjectDigest(subject, decision.operations, approval);
  if (!exact) throw new ConnectorError("approval_mismatch");
  return decision;
}

export function createConnector(config: ConnectorConfig = {}): { readonly invoke: Invoke } {
  const clock = config.clock ?? systemClock;
  const rates = config.rates ?? new RateAccountant();
  const sealer = new CursorSealer(config.cursorKey ?? randomBytes(32));
  const enabledOperations = new Set(config.enabledOperations);
  const quarantined = config.quarantined ?? new Set<string>();
  const remote = config.remote ?? null;
  if (remote !== null && !(remote instanceof RemoteReads)) throw new TypeError("remote reads need a RemoteReads transport");
  for (const id of [...enabledOperations, ...quarantined]) {
    if (!OPERATIONS.has(id)) throw new TypeError("the configuration names an unknown operation");
  }

  const invoke: Invoke = async (context, request, ports = {}, signal) => {
    let call: ToolCall | null = null;
    let decision: Allowed | null = null;
    let gateway: Gateway | null = null;
    let release: ReleaseRunner | null = null;
    let provider: ConnectorError["provider"];
    let auditId: string | null = null;
    let reservation: { readonly id: string } | null = null;
    let replayKey: string | null = null;
    let requestDigest: string | null = null;
    let targets: readonly ResourceBinding[] = [];
    let planDigest: string | null = null;
    const trusted = isHostContext(context);
    const deadline = new Deadline(clock, MAX_DEADLINE_MS, signal);
    let limit: Deadline = deadline;

    const head = () => ({
      contract: CONTRACT as typeof CONTRACT,
      requestId: call?.input.requestId ?? null,
      observedAt: timestamp(clock.now()),
      integration: ports.transport?.integration ?? ("mock" as const),
      source: { registry: REGISTRY_DIGEST, apiVersion: API_VERSION, revision: null as string | null },
      policyRevision: decision?.policyRevision ?? (trusted ? context.policyRevision : null),
      auditId,
      costUnits: gateway?.requests ?? 0,
    });
    const record = (phase: AuditRecord["phase"], outcome: AuditRecord["outcome"], reason: Reason | null): AuditRecord => ({
      phase, outcome, reason,
      at: timestamp(clock.now()),
      requestId: call?.input.requestId ?? null,
      tool: call?.tool ?? null,
      actor: trusted ? context.principal.alias : null,
      project: trusted ? context.project : null,
      env: call?.input.env ?? null,
      decision: decision ? "allow" : "deny",
      operations: phase === "decision" ? (decision?.operations ?? []) : (gateway?.operationsUsed ?? []),
      targets: targets.map((target) => target.ref),
      policyRevision: decision?.policyRevision ?? null,
      authorizationRef: decision?.authorizationRef ?? null,
      approvalRef: decision?.approval?.ref ?? null,
      planDigest, requestDigest,
      responseDigest: gateway?.responseDigest ?? null,
      costUnits: gateway?.requests ?? 0,
      integration: ports.transport?.integration ?? "mock",
      ...(phase === "outcome" && release ? { release: release.evidence } : {}),
      ...(phase === "outcome" && provider ? { provider } : {}),
    });
    const append = async (entry: AuditRecord, within: Deadline): Promise<string> => {
      if (!ports.journal) throw new ConnectorError("dependency_missing");
      try {
        return (await within.race(ports.journal.append(entry))).auditId;
      } catch (error) {
        throw new ConnectorError("audit_failed", { cause: error });
      }
    };
    /** Bookkeeping after the work. It has its own time limit, so that a late answer is still recorded. */
    const close = async (outcome: AuditRecord["outcome"], reason: Reason | null, response: Json | null): Promise<void> => {
      const closing = new Deadline(clock, CLOSING_MS);
      const failures: unknown[] = [];
      const attempt = async (work: () => Promise<unknown>) => {
        try {
          await closing.race(work());
        } catch (error) {
          failures.push(error);
        }
      };
      if (replayKey && ports.replay) {
        const { replay } = ports;
        const key = replayKey;
        const state = response !== null ? ({ state: "done", response } as const) : { state: gateway?.mayHaveChanged ? "unknown" : "released" } as const;
        await attempt(async () => {
          await replay.finish(key, state);
          replayKey = null;
        });
      }
      if (reservation && ports.budget) {
        const { budget } = ports;
        const held = reservation;
        reservation = null;
        await attempt(() => budget.settle(held, gateway?.requests ?? 0));
      }
      await attempt(async () => { auditId = await append(record("outcome", outcome, reason), closing); });
      closing.end();
      if (failures.length) throw asError(failures.at(-1), "dependency_failed");
    };

    let running: Deadline | null = null;
    let started = false;
    try {
      // 1. The host's word on who is calling, and the caller's request.
      if (!trusted) throw new ConnectorError("context_untrusted");
      const checked: ToolCall = parseCall(request);
      call = checked;
      const { tool, input } = checked;
      planDigest = "planDigest" in input ? input.planDigest : null;
      running = new Deadline(clock, input.deadlineMs, deadline.signal);
      limit = running;
      const now = clock.now();
      if (now >= context.lease.expiresAtMs) throw new ConnectorError("context_expired");
      if (!context.assignments.some((each) => each.profile === input.profile && each.env === input.env)) {
        throw new ConnectorError("profile_mismatch");
      }

      // 2. Handles become resources. Unknown and foreign handles get the same answer.
      const resolve = (ref: string) =>
        context.resources.find((r) => r.ref === ref && r.profile === input.profile && r.env === input.env);
      targets = refsOf(checked).map((ref) => resolve(ref) ?? (() => { throw new ConnectorError("resource_not_assigned"); })());

      // 3. The fixed table says which operations this call may use, and what the caller must hold.
      const tuple = tupleOf(checked, targets.map((target) => target.kind));
      if (!tuple) throw new ConnectorError("unsupported_operation");
      const { privilege, operations } = tuple;
      if (!context.capabilities.some((held) => covers(held, privilege))) throw new ConnectorError("capability_missing");
      const { requestId: _requestId, deadlineMs: _deadlineMs, ...scoped } = input;
      requestDigest = digest({ tool, input: scoped as unknown as Json });

      // 4. Every dependency has to be there before anything is decided.
      const { policy, journal, redactor, budget, plans } = ports;
      if (!policy || !journal || !redactor || !budget) throw new ConnectorError("dependency_missing");
      const handler = (ports.handlers?.[tool] ?? BUILT_IN[tool]) as ToolHandler<ToolName> | undefined;
      if (!handler) throw new ConnectorError("dependency_missing");
      const changes = TOOLS[tool].mutates;
      // Remote requests are for reading. The two refusals are separate on purpose: neither relies on the other.
      if (ports.transport && ports.transport.integration !== "mock" && (ports.transport !== remote || changes)) throw new ConnectorError("remote_disabled");
      if (ports.transport === remote && remote !== null && (changes || input.env !== remote.config.environment)) throw new ConnectorError("remote_disabled");
      if (changes && !ports.replay) throw new ConnectorError("dependency_missing");

      if (changes && !policy.beforeChange) throw new ConnectorError("dependency_missing");
      if (planDigest !== null && !plans) throw new ConnectorError("dependency_missing");

      // 5. Policy, and for a change the approval it is bound to.
      const subject = subjectOf(checked, context, privilege);
      const port = async <T>(work: Promise<T>): Promise<T> => {
        try {
          return await limit.race(work);
        } catch (error) {
          throw asError(error, "dependency_failed");
        }
      };
      let plan: Json | null = null;
      if (planDigest !== null && plans) {
        const stored = await port(plans.get(context, planDigest));
        const matches = (() => {
          try {
            return stored !== null && digest(plainCopy(stored)) === planDigest;
          } catch {
            return false;
          }
        })();
        if (!matches) throw new ConnectorError("plan_changed");
        plan = freeze(plainCopy(stored));
      }
      const steps = plan === null ? null : releasePlanOf(plan);
      let releasing: ResourceBinding | null = null;
      if (steps) {
        // No other tool can run a plan with steps, and `cf_validate` only looks at it.
        if (changes && checked.tool !== "cf_deploy") throw new ConnectorError("unsupported_operation");
        if (checked.tool === "cf_deploy") {
          releasing = checkRelease(steps, { context, target: resolve(steps.ref), bundleDigest: checked.input.bundleDigest, now: clock.now(), health: ports.health });
          targets = [releasing];
        }
      }
      const allowed = checkDecision(
        await port(policy.authorize({ context, call: checked, privilege, operations, targets, subject, plan }, limit.signal)),
        { context, now: clock.now(), privilege, operations, subject },
      );
      // Copied, so that the policy object cannot change after it was checked.
      decision = Object.freeze({ ...allowed, operations: Object.freeze([...allowed.operations]) });
      const authorization = decision;

      // 6. Budget, then the claim on the idempotency key.
      reservation = await port(budget.reserve(context, authorization.maxCostUnits));
      if (!reservation) throw new ConnectorError("budget_exhausted");
      if (changes && ports.replay && "idempotencyKey" in input) {
        const key = digest([context.principal.alias, context.project, tool, input.idempotencyKey]);
        const state = await port(ports.replay.claim(key, requestDigest));
        if (state.state === "conflict") throw new ConnectorError("idempotency_conflict");
        if (state.state === "running") throw new ConnectorError("in_progress");
        if (state.state === "unknown") throw new ConnectorError("mutation_outcome_unknown");
        if (state.state === "done") {
          const replayed = answerSchema(tool).parse(state.response) as unknown as Answer;
          await close(replayed.status, null, null);
          return { ...replayed, requestId: input.requestId, auditId, costUnits: 0 } as Result;
        }
        replayKey = key;
      }

      // 7. The decision is on record before the first request.
      auditId = await append(record("decision", "started", null), limit);
      started = true;

      // 8. The handler does the work through a gateway that knows only this call's operations.
      const { page, ...filter } = scoped as typeof scoped & { page?: { limit: number } };
      gateway = new Gateway({
        context, authorization, operations, ports, clock, rates, sealer, enabledOperations, quarantined, deadline: limit,
        remote: ports.transport === remote ? remote : null, stepsOnly: steps !== null,
        cursorBinding: digest({
          actor: context.principal.alias, project: context.project, policy: context.policyRevision, registry: REGISTRY_DIGEST,
          tool, limit: page?.limit ?? null, filter: filter as unknown as Json,
        }),
      });
      const open = gateway;
      if (steps && releasing && planDigest !== null) {
        release = new ReleaseRunner({
          plan: steps, planDigest, approvalRef: authorization.approval!.ref, target: releasing, context, gateway: open, health: ports.health,
          integration: ports.transport?.integration ?? "mock", deadline: limit, clock,
        });
      }
      const runner = release;
      const scope: HandlerScope = {
        context, targets, plan, authorization, clock, resolve, signal: limit.signal,
        // Only the public methods. The one that a release step uses is not among them.
        gateway: { read: (id, at) => open.read(id, at), list: (id, at, page, project) => open.list(id, at, page, project), mutate: (id, at) => open.mutate(id, at) },
        ...(runner ? { release: { plan: runner.plan, run: (id, upload) => runner.run(id, upload), get next() { return runner.next; }, get evidence() { return runner.evidence; } } } : {}),
        slice: (items, at, revision) => open.slice(items, at, revision),
        find: (kind, nativeId, near) =>
          byIdentity(context).get(`${kind}\n${nativeId}`)?.find(
            (r) => r.accountId === near.accountId &&
              (near.zoneId === null || r.zoneId === null || r.zoneId === near.zoneId) && r.profile === input.profile && r.env === input.env,
          ),
      };
      let answer: HandlerAnswer<ToolName>;
      try {
        answer = await limit.race(handler(input as never, scope));
      } finally {
        open.close();
      }

      // 9. The answer is checked, redacted, checked again and searched for anything that must not leave.
      const schema = TOOLS[tool].data;
      const valid = (data: unknown): Json => {
        const parsed = schema.safeParse(data);
        if (!parsed.success) throw new ConnectorError("output_invalid");
        return parsed.data as Json;
      };
      const about = { tool, privilege };
      const data = valid(await port(redactor.redact(valid(visible(plainCopy(answer.data))), about)));
      const stated = answer.coverage ?? NO_COVERAGE;
      // A handler cannot call a release finished that is not.
      const coverage = runner ? { ...stated, gaps: [...new Set([...stated.gaps, ...runner.gaps])].sort() } : stated;
      const evidence = [...(answer.evidence ?? [])];
      assertSafe([data, evidence, [...coverage.gaps]], context);
      const text = canonical(data);
      let artifact: string | null = null;
      if (Buffer.byteLength(text) > MAX_INLINE_BYTES) {
        if (!ports.artifacts) throw new ConnectorError("response_too_large");
        artifact = (await port(ports.artifacts.put(context, text))).ref;
      }
      // A revision taken during a call with a withdrawn authorization must not be handed out either.
      if ((await port(policy.isCurrent(context, authorization))) !== true) throw new ConnectorError("scope_revoked");
      const revision = answer.revision ?? open.responseDigest;
      const base = head();
      const complete = coverage.complete && coverage.gaps.length === 0 && coverage.nextCursor === null;
      const result = {
        ...base, tool, status: coverage.gaps.length ? "partial" : "ok",
        source: { ...base.source, revision: revision === null ? null : digest(revision) },
        coverage: { ...coverage, gaps: [...coverage.gaps], complete }, evidence, artifact,
        data: artifact === null ? data : null,
      };
      const parsed = answerSchema(tool).safeParse(result);
      if (!parsed.success) throw new ConnectorError("output_invalid");

      // 10. The outcome is on record before the caller sees it.
      await close(parsed.data.status, null, parsed.data as unknown as Json);
      return { ...parsed.data, auditId } as unknown as Result;
    } catch (caught) {
      let error = asError(caught, "internal");
      const open = gateway as Gateway | null;
      open?.close();
      provider = error.provider;
      if (open?.mayHaveChanged) error = new ConnectorError("mutation_outcome_unknown", { cause: caught });
      try {
        await close(error.code, error.reason, null);
      } catch (failure) {
        // A refusal stays a refusal. Anything that had started is reported as not recorded, unless it may have changed something.
        if (started && !open?.mayHaveChanged) error = asError(failure, "audit_failed");
      }
      const failed: FailureResult = {
        ...head(), tool: (call as ToolCall | null)?.tool ?? null, status: "error",
        error: {
          code: error.code, reason: error.reason, message: REASONS[error.reason][1], retryable: error.retryable,
          retryAfterMs: error.retryAfterMs ?? null,
        },
      };
      return failed;
    } finally {
      running?.end();
      deadline.end();
    }
  };
  return Object.freeze({ invoke });
}
