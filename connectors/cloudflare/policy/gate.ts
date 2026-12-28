/**
 * The only way from an agent's request to the provider.
 *
 *   request -> closed schema -> profile, caller, operation, resource, plan, approval, budget (one transaction)
 *           -> credential -> state read back -> all of it again (one transaction) -> provider
 *           -> secret check -> redaction -> authority again -> recorded outcome -> agent
 *
 * The request holds no actor, limit, credential or approval text, because those fields do not exist in it. A refusal
 * before the credential step contacts nobody. The provider adapter is handed in, and Session A owns the real one.
 */
import { assertAgrees } from "../audit/review.ts";
import { AsyncLocalStorage } from "node:async_hooks";
import { type Lease, Credentials } from "../identity/credentials.ts";
import { type Principal, PRINCIPAL, type Profile, References, type Target } from "../identity/profile.ts";
import type { Secret } from "../identity/vault.ts";
import { echoes, projectionFor, redact, type Redaction } from "../audit/redact.ts";
import { type Json, strictParse } from "./canonical.ts";
import { type CursorBinding, Cursors } from "./cursor.ts";
import { isChangeRequest, parsePlan, parseRequest, type Plan, type Request } from "./documents.ts";
import type { Admission, Caller, Ledger } from "./ledger.ts";
import { type Kind, type Operation, type Rule, RULES } from "./operations.ts";
import { codeOf, Denied, type Reason } from "./reasons.ts";
import { DIGEST, NAME } from "./shape.ts";

/** One call with everything resolved. Provider IDs come from the signed profile, never from a request. */
export interface ProviderCall {
  readonly operation: Operation;
  readonly kind: Kind;
  readonly permission: string;
  readonly account: string;
  readonly zone: string | null;
  readonly id: string | null;
  readonly limit: number | null;
  readonly cursor: string | null;
  readonly base_state_digest: string | null;
  readonly desired_state_digest: string | null;
  readonly artifact_digest: string | null;
  readonly attempt: string;
}
export interface Control {
  readonly signal: AbortSignal;
  /** An adapter with several steps asks this before each one and stops when it is not null. */
  readonly stillAuthorized: () => Reason | null;
}
export interface ProviderReply {
  /** `refused`: the provider said no and changed nothing. Anything unclear is `unknown`. */
  readonly outcome: "ok" | "refused" | "unavailable" | "unknown";
  readonly status: number | null;
  readonly body: unknown;
  readonly next: string | null;
  readonly cost_microusd: number;
}
export interface Provider {
  /** Digest of the resource's present state. */
  observe(call: ProviderCall, secret: Secret, control: Control): Promise<string>;
  execute(call: ProviderCall, secret: Secret, control: Control): Promise<ProviderReply>;
}
export interface PlanSource {
  get(digest: string): Promise<unknown>;
}

/** The answer to an agent. Session A's envelope of model#59 wraps it. */
export interface Result {
  readonly request_id: string | null;
  readonly status: "ok" | "denied" | "failed" | "unknown_effect" | "withheld";
  readonly reason: Reason | null;
  readonly data: Json;
  readonly trust: "untrusted_data";
  readonly redaction: Readonly<Redaction> | null;
  readonly next_cursor: string | null;
  readonly attempt: string | null;
  readonly repeated: boolean;
}

/** Made only by `Gate.session`. A copy, or an object of the same shape from JSON, is refused. */
export interface Context {
  readonly principal: Principal;
  readonly task: string;
  readonly session: string;
}

export interface GateParts {
  readonly ledger: Ledger;
  readonly references: References;
  readonly credentials: Credentials;
  readonly cursors: Cursors;
  readonly provider: Provider;
  readonly plans: PlanSource;
  readonly clock: () => number;
}

const NOTHING = { data: null, trust: "untrusted_data", redaction: null, next_cursor: null, attempt: null, repeated: false } as const;
const MAX_REPLY_BYTES = 256 * 1024;

export class Gate {
  readonly #parts: GateParts;
  readonly #contexts = new WeakSet<object>();
  /** Set while a provider adapter runs, so code that it calls cannot start another request. */
  readonly #inside = new AsyncLocalStorage<true>();

  constructor(parts: GateParts) {
    assertAgrees(parts.ledger);
    this.#parts = parts;
  }

  /** For the host, after it has authenticated the caller. */
  session(principal: Principal, task: string, session: string): Context {
    const context = Object.freeze({ principal: PRINCIPAL(principal), task: NAME(task), session: NAME(session) });
    this.#contexts.add(context);
    return context;
  }

  #caller(context: Context): Caller {
    if (!this.#contexts.has(context) || this.#inside.getStore()) throw new Denied("context_not_host_made");
    return context;
  }

  /** What the caller may do now, with references instead of provider IDs. No provider call. */
  capabilities(context: Context, project: string, environment: Profile["environment"]): { ref: string; kind: string; alias: string; operations: string[] }[] {
    const { ledger, references } = this.#parts;
    const { profile, rules } = ledger.permitted(this.#caller(context), project, environment);
    return references.all(profile).map((t) => {
      const fits = (r: Rule): boolean =>
        t.type === "scope" ? r.operation === "list" && r.scope === t.kind : r.operation !== "list" && r.kind === t.kind && (r.risk === "R" || r.risk === "S" || t.resource.access === "modify");
      const operations = rules.filter(fits).map((r) => (r.operation === "list" ? `list:${r.kind}` : r.operation));
      return { ref: t.ref, kind: t.kind, alias: t.type === "scope" ? t.alias : t.resource.alias, operations };
    });
  }

  async invoke(context: Context, raw: string | Uint8Array): Promise<Result> {
    let id: string | null = null;
    try {
      const caller = this.#caller(context);
      const request = parseRequest(strictParse(raw, "request_malformed"));
      id = request.request_id;
      return { request_id: id, ...(await this.#run(caller, request)) };
    } catch (error) {
      if (!(error instanceof Denied) || !RECORDED.has(error)) this.#recordEarly(context, codeOf(error));
      return { request_id: id, status: "denied", reason: codeOf(error), ...NOTHING };
    }
  }

  #recordEarly(context: Context, code: Reason): void {
    try {
      this.#parts.ledger.refuse(this.#contexts.has(context) ? context.principal.id : null, code);
    } catch {
      // The request is refused either way. A database error would show paths, so it does not go to the caller.
    }
  }

  async #run(caller: Caller, request: Request): Promise<Omit<Result, "request_id">> {
    const { ledger, references, plans } = this.#parts;
    let plan: Plan | null = null;
    if (isChangeRequest(request)) {
      let found: unknown;
      try {
        found = await plans.get(request.plan_digest);
      } catch {
        found = null;
      }
      plan = found === null || found === undefined ? null : parsePlan(found);
    }
    let admission: Admission;
    try {
      admission = ledger.admit(caller, request, (p, ref) => references.resolve(p, ref), plan);
    } catch (error) {
      throw recorded(error);
    }
    if (admission.earlier) return repeated(admission);
    return within(request.deadline_ms, (deadline) => this.#perform(caller, request, plan, admission, deadline));
  }

  async #perform(caller: Caller, request: Request, plan: Plan | null, admission: Admission, deadline: AbortSignal): Promise<Omit<Result, "request_id">> {
    const { ledger } = this.#parts;
    const { attempt, profile, rule, target } = admission;
    const stop = <T>(work: Promise<T>): Promise<T> => withDeadline(work, deadline);

    let lease: Lease | null = null;
    let call: ProviderCall;
    let binding: CursorBinding;
    try {
      const zone = zoneOf(profile, target);
      let observed: string | null = null;
      if (plan) observed = await this.#observe(profile, target, attempt, deadline);
      lease = await stop(this.#parts.credentials.lease(profile, rule, zone));
      binding = {
        project: profile.project, environment: profile.environment, principal: caller.principal.id, session: caller.session,
        profile_digest: admission.bound.profile_digest, epoch: admission.bound.epoch, generation: lease.generation,
        operation: rule.operation, kind: rule.kind, ref: target.ref,
      }; // prettier-ignore
      const cursor = isChangeRequest(request) || request.cursor === null ? null : this.#parts.cursors.open(binding, request.cursor, this.#parts.clock());
      call = callOf(rule, target, profile, attempt, { limit: isChangeRequest(request) ? null : request.limit, cursor, plan });
      deadline.throwIfAborted();
      ledger.dispatch(attempt, lease.generation, lease.handle, observed);
    } catch (error) {
      lease?.secret.destroy();
      const code = codeOf(error);
      // Nothing was sent. `dispatch` has recorded its own refusal; the attempt still needs its one terminal state.
      ledger.finish(attempt, "cancelled", { reason: code });
      return { ...NOTHING, status: "denied", reason: code, attempt };
    }

    const { secret, handle, generation } = lease;
    const stillAuthorized = (): Reason | null => ledger.stillAuthorized(attempt, handle, generation);
    let reply: ProviderReply;
    let leaked: boolean;
    try {
      const running = this.#inside.run(true, () => this.#parts.provider.execute(call, secret, { signal: deadline, stillAuthorized }));
      reply = checkedReply(await stop(running));
      leaked = echoes(secret, [reply.body as Json, reply.next]);
    } catch {
      // An exception may quote a request, so nothing of it is kept.
      reply = { outcome: "unknown", status: null, body: null, next: null, cost_microusd: 0 };
      leaked = false;
    } finally {
      secret.destroy();
    }

    const facts = { status: reply.status, cost: reply.cost_microusd };
    if (reply.outcome !== "ok") {
      const unsure = plan !== null && reply.outcome !== "refused";
      this.#close(attempt, unsure ? "unknown" : "failed", { ...facts, reason: "internal" });
      return { ...NOTHING, status: unsure ? "unknown_effect" : "failed", reason: "internal", attempt };
    }
    let result: { data: Json; redaction: Redaction } | null = null;
    let next: string | null = null;
    if (!leaked && plan === null) {
      result = this.#project(rule, target, profile, reply.body);
      if (reply.next !== null) next = this.#parts.cursors.seal(binding, reply.next, this.#parts.clock());
    }
    // A change has happened, so it is recorded as such. Data is released only to a caller who is still allowed.
    const why: Reason | null = leaked ? "integrity_failed" : plan === null ? stillAuthorized() : null;
    const evidence = result && !why ? { evidence: result as unknown as Json, keepDays: profile.retention.evidence_days } : {};
    const closed = this.#close(attempt, plan ? "succeeded" : why ? "withheld" : "succeeded", { ...facts, ...(why ? { reason: why } : {}), ...evidence });
    if (!closed) return { ...NOTHING, status: plan ? "unknown_effect" : "withheld", reason: "internal", attempt };
    if (why) return { ...NOTHING, status: plan ? "ok" : "withheld", reason: why, attempt };
    return { ...NOTHING, status: "ok", reason: null, data: result?.data ?? null, redaction: result?.redaction ?? null, next_cursor: next, attempt };
  }

  /** False when the outcome could not be recorded. The attempt then stays open until `recover` finds it. */
  #close(...args: Parameters<Ledger["finish"]>): boolean {
    try {
      this.#parts.ledger.finish(...args);
      return true;
    } catch {
      return false;
    }
  }

  /** Read the present state of a resource with the reader's credential, never with the writer's. */
  async #observe(profile: Profile, target: Target, attempt: string, signal: AbortSignal): Promise<string> {
    const rule = RULES.get(`inspect:${target.kind}`);
    if (!rule) throw new Denied("operation_unregistered");
    const lease = await withDeadline(this.#parts.credentials.lease(profile, rule, zoneOf(profile, target)), signal);
    try {
      const call = callOf(rule, target, profile, attempt, { limit: null, cursor: null, plan: null });
      const reading = this.#inside.run(true, () => this.#parts.provider.observe(call, lease.secret, { signal, stillAuthorized: () => null }));
      return DIGEST(await withDeadline(reading, signal));
    } catch {
      throw new Denied("state_changed"); // A state that cannot be read is not the expected state.
    } finally {
      lease.secret.destroy();
    }
  }

  /** For the operator: settle one unknown effect by reading, never by repeating the change. */
  async reconcile(attempt: string): Promise<"applied" | "not_applied" | "unresolved"> {
    const { ledger, references } = this.#parts;
    const { bound, profile } = ledger.reconcilable(attempt);
    const observed = await within(30_000, (signal) => this.#observe(profile, references.resolve(profile, bound.ref), attempt, signal));
    return ledger.reconcile(attempt, observed);
  }

  #project(rule: Rule, target: Target, profile: Profile, body: unknown): { data: Json; redaction: Redaction } {
    const { references } = this.#parts;
    const zone = target.type === "scope" ? (target.kind === "zone" ? target.alias : null) : target.resource.zone;
    const link = (kind: Kind, id: string, zoned: boolean): string | null => {
      if (!zoned) return references.of(profile, kind, id, null);
      return profile.zones.map((z) => references.of(profile, kind, id, z.alias)).find((r) => r !== null) ?? null;
    };
    const shape = projectionFor(rule.operation, rule.kind);
    if (rule.operation !== "list") return redact(shape, body as Json, link);
    // Only owned items are shown. That others exist, or how many, is not said: the account may be shared.
    const total: Redaction = { dropped: 0, shortened: 0, screened: 0, unowned_links: 0 };
    const items: Json[] = [];
    for (const item of Array.isArray(body) ? (body as Json[]) : []) {
      if (typeof item !== "object" || item === null || Array.isArray(item)) continue;
      const { id, ...rest } = item as { readonly [key: string]: Json };
      const ref = typeof id === "string" ? references.of(profile, rule.kind, id, rule.kind === "zone" ? (profile.zones.find((z) => z.id === id)?.alias ?? null) : zone) : null;
      if (ref === null) continue;
      const { data, redaction } = redact(shape, rest, link);
      for (const key of Object.keys(total) as (keyof Redaction)[]) total[key] += redaction[key];
      items.push({ ref, ...(data as { [key: string]: Json }) });
    }
    return { data: items, redaction: total };
  }
}

const RECORDED = new WeakSet<Denied>();
function recorded(error: unknown): unknown {
  if (error instanceof Denied) RECORDED.add(error);
  return error;
}

function repeated({ attempt, earlier }: Admission): Omit<Result, "request_id"> {
  const state = earlier!.state;
  const status = state === "succeeded" ? "ok" : state === "failed" || state === "cancelled" ? "failed" : "unknown_effect";
  return { ...NOTHING, status, reason: null, attempt, repeated: true };
}

function zoneOf(profile: Profile, target: Target): string | null {
  const alias = target.type === "scope" ? (target.kind === "zone" ? target.alias : null) : target.resource.zone;
  return profile.zones.find((z) => z.alias === alias)?.id ?? null;
}

function callOf(rule: Rule, target: Target, profile: Profile, attempt: string, more: { limit: number | null; cursor: string | null; plan: Plan | null }): ProviderCall {
  return Object.freeze({
    operation: rule.operation, kind: rule.kind, permission: rule.permission, account: profile.account.id, zone: zoneOf(profile, target),
    id: target.type === "resource" ? target.resource.id : null, limit: more.limit, cursor: more.cursor,
    base_state_digest: more.plan?.base_state_digest ?? null, desired_state_digest: more.plan?.desired_state_digest ?? null,
    artifact_digest: more.plan?.artifact_digest ?? null, attempt,
  }); // prettier-ignore
}

function checkedReply(reply: ProviderReply): ProviderReply {
  const cost = Number.isSafeInteger(reply.cost_microusd) && reply.cost_microusd >= 0 ? reply.cost_microusd : null;
  const status = reply.status === null || (Number.isSafeInteger(reply.status) && reply.status >= 100 && reply.status <= 599) ? reply.status : null;
  if (cost === null || !["ok", "refused", "unavailable", "unknown"].includes(reply.outcome)) throw new Denied("internal");
  // Only plain, bounded JSON goes on: no getters, no `toJSON`, no prototype.
  const text = JSON.stringify([reply.body ?? null, reply.next]);
  if (Buffer.byteLength(text) > MAX_REPLY_BYTES) throw new Denied("internal");
  const [body, next] = JSON.parse(text) as [Json, unknown];
  if (next !== null && typeof next !== "string") throw new Denied("internal");
  return { outcome: reply.outcome, status, body, next, cost_microusd: cost };
}

/** Unlike `AbortSignal.timeout`, this timer keeps the process alive until the attempt has its outcome. */
async function within<T>(ms: number, work: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), ms);
  try {
    return await work(controller.signal);
  } finally {
    clearTimeout(timer);
  }
}

function withDeadline<T>(work: Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const late = (): void => reject(new Denied("internal"));
    if (signal.aborted) late();
    signal.addEventListener("abort", late, { once: true });
    work.then(resolve, reject).finally(() => signal.removeEventListener("abort", late));
  });
}
