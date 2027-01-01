/**
 * The only way to the provider. A gateway lives for one call and can use only the operations that the call's tuple and
 * its authorization have in common. It checks the authorization again before every request.
 */
import { digest, sha256 } from "../contracts/v1/canonical.ts";
import type { Json } from "../contracts/v1/canonical.ts";
import { stepOf } from "../contracts/v1/change.ts";
import type { SentChange, StepPlan } from "../contracts/v1/change.ts";
import type { HostContext } from "../contracts/v1/context.ts";
import { ConnectorError } from "../contracts/v1/errors.ts";
import type { Reason } from "../contracts/v1/errors.ts";
import type {
  Allowed, ChangeInput, Clock, GatewayPort, OperationAnswer, OperationInput, PagedAnswer, PendingChange, Ports, ProviderRequest, ProviderResponse,
} from "../contracts/v1/ports.ts";
import { Cursor } from "../contracts/v1/primitives.ts";
import type { Page } from "../contracts/v1/primitives.ts";
import type { Kind } from "../contracts/v1/tools.ts";
import { API_ORIGIN, OPERATIONS } from "../registry/registry.ts";
import type { Operation } from "../registry/registry.ts";
import { parseJson, readBody } from "./body.ts";
import { Deadline } from "./clock.ts";
import { START } from "./cursor.ts";
import type { CursorSealer, Position } from "./cursor.ts";
import { adapterFor } from "./providers/index.ts";
import { errorCodesOf } from "./providers/rest.ts";
import type { Answer, BuildInput } from "./providers/types.ts";
import { evidenceDigestOf } from "./providers/wrangler.ts";
import { readRateHeaders } from "./ratelimit.ts";
import type { RateAccountant } from "./ratelimit.ts";
import type { RemoteReads } from "./remote.ts";

export const MAX_READ_RETRIES = 2;
/** For all requests of one call together, so that a long list cannot multiply the retries. */
export const MAX_CALL_RETRIES = 6;
const MAX_ERROR_BYTES = 16 * 1024;
const ERROR_BODY_MS = 1_000;
export const MAX_PAGES = 10;
const MAX_SCANNED_RECORDS = 1000;
const CURSOR_RECENT_KEYS = 32;
export const MAX_REQUESTS = 64;
export const MAX_RESPONSE_BYTES = 8 * 1024 * 1024;
const BACKOFF_MS = 250;

/** Path parts that name a resource. They are always filled from the assigned resource, never by a handler. */
const IDENTITY: Readonly<Record<string, readonly Kind[]>> = {
  script_name: ["worker"], project_name: ["pages_project"], database_id: ["d1_database"], bucket_name: ["r2_bucket"],
  namespace_id: ["kv_namespace"], queue_id: ["queue"], dns_record_id: ["dns_record"], route_id: ["worker_route"],
  ruleset_id: ["zone_ruleset", "account_ruleset"], app_id: ["access_app"], policy_id: ["access_policy"],
};
/** Provider identifiers of the same resource under another name. */
const ALIASES = new Set(["external_script_id"]);
const CREDENTIAL_HEADERS = new Set(["authorization", "x-amz-date", "x-amz-content-sha256", "x-amz-security-token"]);
/** Object storage has one host per account, so the host is part of the scope. */
const R2_HOST = /^([0-9a-f]{32})(?:\.(?:eu|fedramp|us))?\.r2\.cloudflarestorage\.com$/;
const TRANSIENT: ReadonlySet<Reason> = new Set<Reason>(["rate_limited", "provider_unavailable", "response_interrupted"]);

export interface GatewayOptions {
  readonly context: HostContext;
  readonly authorization: Allowed;
  /** Operations of the call's tuple. */
  readonly operations: readonly string[];
  readonly ports: Ports;
  readonly deadline: Deadline;
  readonly clock: Clock;
  readonly rates: RateAccountant;
  readonly sealer: CursorSealer;
  /** Ties cursors to this caller, tool and input. */
  readonly cursorBinding: string;
  readonly enabledOperations: ReadonlySet<string>;
  readonly quarantined: ReadonlySet<string>;
  /** The one transport that may leave the machine. Null while remote reads are off. */
  readonly remote?: RemoteReads | null;
  /** The approved steps. Every change must be one of them. */
  readonly steps?: StepPlan | null;
}

function classify(status: number): Reason | null {
  // Nobody asks for a range here, so a part is not the answer.
  if (status === 206) return "response_interrupted";
  if (status >= 200 && status < 300) return null;
  // Redirects are never followed: they could carry the credential to another origin.
  if (status < 400) return "provider_schema_changed";
  if (status === 401) return "provider_unauthenticated";
  if (status === 403) return "provider_forbidden";
  if (status === 404 || status === 410) return "provider_not_found";
  if (status === 409 || status === 412) return "provider_conflict";
  if (status === 429) return "rate_limited";
  if (status === 408 || status >= 500) return "provider_unavailable";
  return "provider_rejected";
}

/** Status codes that say the provider refused a change before it did anything. */
const REFUSED = new Set([400, 401, 403, 404, 405, 409, 410, 412, 413, 415, 422, 429]);

const asConnectorError = (error: unknown, reason: Reason): ConnectorError =>
  error instanceof ConnectorError ? error : new ConnectorError(reason, { cause: error });

/**
 * A plain copy of what a handler asks for, taken once. A handler keeps its object, and could otherwise change it between
 * the check and the request, or answer differently each time it is read. Digest and request both come from this copy.
 */
function copyOf(input: OperationInput): OperationInput {
  const { target, path, query, body } = input;
  let plain: Json | undefined;
  try {
    plain = body === undefined ? undefined : (JSON.parse(JSON.stringify(body)) as Json);
  } catch (error) {
    throw new ConnectorError("request_malformed", { cause: error });
  }
  return { target, ...(path && { path: { ...path } }), ...(query && { query: { ...query } }), ...(plain !== undefined && { body: plain }) };
}

export class Gateway implements GatewayPort {
  readonly #o: GatewayOptions;
  readonly #sentMutations = new Set<string>();
  readonly #used = new Set<string>();
  readonly #pendingReads = new Map<string, { answer: Promise<Answer>; shared: boolean }>();
  readonly #digests: string[] = [];
  #requests = 0;
  #retries = 0;
  /** The first refusal. Nothing is sent after it, even if a handler carries on. */
  #denied: ConnectorError | null = null;
  readonly #changes: SentChange[] = [];
  /** The change that is out now. The call can end while it is. */
  #open: SentChange | null = null;
  #closed = false;
  #mayHaveChanged = false;
  /** A complete read happened since the last change, so the handler can know the present state. */
  #observed = false;

  constructor(options: GatewayOptions) {
    this.#o = options;
  }

  get requests(): number {
    return this.#requests;
  }
  get operationsUsed(): readonly string[] {
    return [...this.#used].sort();
  }
  /** Digest over the answers in the order they were read. */
  get responseDigest(): string | null {
    return this.#digests.length ? digest(this.#digests) : null;
  }
  /** True once a change was sent, unless the provider clearly refused it. */
  get mayHaveChanged(): boolean {
    return this.#mayHaveChanged;
  }
  /** Every change that was sent, in its order. */
  get changes(): readonly SentChange[] {
    return this.#open ? [...this.#changes, this.#open] : [...this.#changes];
  }
  /** A handler that keeps running after its call ended can send nothing more. */
  close(): void {
    this.#closed = true;
  }

  /** Remember a refusal by policy, scope or provider. A used-up budget is not one: what was read stays valid. */
  #refused(error: ConnectorError): ConnectorError {
    if (error.code === "denied" && error.reason !== "budget_exhausted") this.#denied ??= error;
    return error;
  }

  #operation(id: string): Operation {
    try {
      return this.#permitted(id);
    } catch (error) {
      throw this.#refused(error as ConnectorError);
    }
  }

  #permitted(id: string): Operation {
    const { authorization, operations, enabledOperations, quarantined, remote = null, ports } = this.#o;
    if (this.#denied) throw this.#denied;
    const operation = OPERATIONS.get(id);
    if (!operation || !operations.includes(id)) throw new ConnectorError("unsupported_operation");
    if (!authorization.operations.includes(id)) throw new ConnectorError("policy_denied");
    if (quarantined.has(id)) throw new ConnectorError("operation_quarantined");
    if (operation.state === "unavailable" || (operation.state === "gated" && !enabledOperations.has(id))) {
      throw new ConnectorError("operation_disabled");
    }
    // Asked here as well as in the transport, so that no credential is fetched for a request that cannot be sent.
    if (operation.audience !== "wrangler" && ports.transport) {
      if (ports.transport.integration !== "mock" && ports.transport !== remote) throw new ConnectorError("remote_disabled");
      const reason = remote && ports.transport === remote ? remote.refusal(id, true) : null;
      if (reason) throw new ConnectorError(reason);
    }
    return operation;
  }

  #input(operation: Operation, input: OperationInput, page: BuildInput["page"]): BuildInput {
    const { context } = this.#o;
    // The binding must be the host's own object. A copy with another account in it is refused.
    const target = context.resources.find((resource) => resource === input.target);
    if (!target) throw this.#refused(new ConnectorError("resource_not_assigned"));
    const names = [...operation.path.matchAll(/\{([a-z_]+)\}/g)].map((match) => match[1]!);
    const given = input.path ?? {};
    for (const name of Object.keys(given)) if (!names.includes(name)) throw new ConnectorError("request_malformed");
    const path = Object.fromEntries(
      names.map((name) => {
        const identity = name === "account_id" ? target.accountId : name === "zone_id" ? target.zoneId : undefined;
        const kinds = IDENTITY[name];
        const own = identity !== undefined || kinds !== undefined || ALIASES.has(name);
        if (own && Object.hasOwn(given, name)) throw new ConnectorError("request_malformed");
        if (kinds && !kinds.includes(target.kind)) throw new ConnectorError("request_malformed");
        const value = identity ?? (kinds ? target.nativeId : ALIASES.has(name) ? target.otherIds?.[name] : given[name]);
        if (typeof value !== "string") throw new ConnectorError("request_malformed");
        return [name, value];
      }),
    );
    const query = Object.fromEntries(Object.entries(input.query ?? {}).map(([name, value]) => [name, String(value)]));
    return { operation, target, path, query, body: input.body, page };
  }

  #checkCall(): void {
    const { context, authorization, clock, deadline } = this.#o;
    if (this.#closed) throw new ConnectorError("cancelled");
    if (this.#denied) throw this.#denied;
    if (deadline.signal.aborted) throw deadline.signal.reason;
    if (clock.now() >= context.lease.expiresAtMs) throw this.#refused(new ConnectorError("context_expired"));
    if (clock.now() >= authorization.expiresAtMs) throw this.#refused(new ConnectorError("scope_revoked"));
  }

  async #checkAuthorization(): Promise<void> {
    const { context, authorization, deadline, ports } = this.#o;
    this.#checkCall();
    if (!ports.policy) throw new ConnectorError("dependency_missing");
    let current = false;
    try {
      current = await deadline.race(ports.policy.isCurrent(context, authorization));
    } catch (error) {
      throw asConnectorError(error, "dependency_failed");
    }
    if (current !== true) throw this.#refused(new ConnectorError("scope_revoked"));
    // The policy port can yield while another read is refused or the handler is closed.
    this.#checkCall();
  }

  async #compareState(change: PendingChange): Promise<void> {
    const { context, authorization, deadline, ports } = this.#o;
    let same = false;
    try {
      same = (await deadline.race(ports.policy!.beforeChange!(context, authorization, change))) === true;
    } catch (error) {
      throw asConnectorError(error, "dependency_failed");
    }
    if (!same) throw new ConnectorError("source_changed");
  }

  #checkBudget(): void {
    const { authorization } = this.#o;
    if (this.#requests >= Math.min(MAX_REQUESTS, authorization.maxCostUnits)) throw new ConnectorError("budget_exhausted");
  }

  async #dispatch(request: ProviderRequest, { operation, target }: BuildInput, lastCheck: () => Promise<void>, onSend: () => void): Promise<ProviderResponse> {
    const { ports, context, deadline, rates, clock } = this.#o;
    if (request.audience === "wrangler") {
      const evidence = ports.releaseEvidence;
      if (!evidence) throw new ConnectorError("dependency_missing");
      this.#used.add(operation.id);
      const text = await deadline.race(evidence.read(context, evidenceDigestOf(request.url), deadline.signal));
      return { status: 200, headers: {}, body: (async function* () { yield Buffer.from(text); })() };
    }
    const { transport, credentials } = ports;
    if (!transport || !credentials) throw new ConnectorError("dependency_missing");
    if (transport.integration !== "mock" && (transport !== this.#o.remote || operation.mutates)) throw this.#refused(new ConnectorError("remote_disabled"));
    const url = new URL(request.url);
    const ownOrigin = request.audience === "r2-s3" ? R2_HOST.exec(url.hostname)?.[1] === target.accountId : url.origin === API_ORIGIN;
    if (!ownOrigin || url.protocol !== "https:" || url.username || url.port) throw new ConnectorError("internal");
    const initialWait = rates.wait(context.vaultBinding, operation.audience, clock);
    if (initialWait > 0 && initialWait >= deadline.remainingMs) {
      throw new ConnectorError("rate_limited", { retryAfterMs: Math.ceil(initialWait) });
    }
    let extra: Readonly<Record<string, string>>;
    try {
      extra = await deadline.race(
        credentials.headersFor(context, { request, permission: operation.permission ?? "" }, deadline.signal),
      );
    } catch (error) {
      throw asConnectorError(error, "dependency_failed");
    }
    const headers: Record<string, string> = { ...request.headers };
    for (const [name, value] of Object.entries(extra)) {
      if (!CREDENTIAL_HEADERS.has(name.toLowerCase()) || /[\r\n\0]/.test(value)) throw new ConnectorError("dependency_failed");
      headers[name.toLowerCase()] = value;
    }
    // Claim rate and cost capacity in the same turn as sending. Credentials and policy can wait while another call
    // learns of a tighter provider limit. Recheck authority and mutation preconditions after every rate wait.
    for (;;) {
      this.#checkCall();
      await lastCheck();
      await this.#checkAuthorization();
      this.#checkCall();
      this.#checkBudget();
      const wait = rates.admit(context.vaultBinding, operation.audience, clock);
      if (wait === 0) break;
      if (wait >= deadline.remainingMs) throw new ConnectorError("rate_limited", { retryAfterMs: Math.ceil(wait) });
      await deadline.sleep(wait);
    }
    onSend();
    this.#used.add(operation.id);
    this.#requests += 1;
    try {
      const response = await deadline.race(transport.send({ ...request, headers }, deadline.signal));
      const received = Object.entries(response.headers).map(([name, value]) => [name.toLowerCase(), value]);
      return { status: response.status, body: response.body, headers: Object.fromEntries(received) };
    } catch (error) {
      throw asConnectorError(error, "provider_unavailable");
    }
  }

  /** One request and its complete answer. */
  async #once(input: BuildInput, lastCheck: () => Promise<void>, onSend: () => void, onStatus: (status: number) => void): Promise<Answer> {
    const { operation } = input;
    const { rates, clock, deadline, context } = this.#o;
    this.#checkBudget();
    await this.#checkAuthorization();
    const adapter = adapterFor(operation, Boolean(this.#o.remote));
    const request = await deadline.race(Promise.resolve(adapter.build(input)));
    const response = await this.#dispatch(request, input, lastCheck, onSend);
    onStatus(response.status);
    const rate = readRateHeaders(response.headers, clock.now());
    rates.observe(context.vaultBinding, operation.audience, response.status, rate, clock);
    const reason = classify(response.status);
    if (reason) {
      const wait = rate.retryAfterMs ?? (response.status === 429 ? rate.resetMs : null);
      const provider = { status: response.status, codes: await this.#errorCodes(response) };
      throw this.#refused(new ConnectorError(reason, { retryAfterMs: wait ?? undefined, provider }));
    }
    const body = await readBody(response, MAX_RESPONSE_BYTES, deadline);
    this.#digests.push(sha256(body.toString("latin1")));
    const answer = adapter.read(input, { headers: response.headers, body });
    if (!operation.mutates) this.#observed = true;
    return answer;
  }

  /** Only the numbers of the provider's errors. A body that is late, large or not JSON gives none. */
  async #errorCodes(response: ProviderResponse): Promise<readonly number[]> {
    const limit = new Deadline(this.#o.clock, ERROR_BODY_MS, this.#o.deadline.signal);
    try {
      const answer = parseJson(await readBody(response, MAX_ERROR_BYTES, limit));
      return errorCodesOf(typeof answer === "object" && answer !== null && !Array.isArray(answer) ? (answer as Readonly<Record<string, Json>>)["errors"] : undefined);
    } catch {
      return [];
    } finally {
      limit.end();
    }
  }

  async #readWithRetries(input: BuildInput): Promise<Answer> {
    const { clock, deadline } = this.#o;
    for (let attempt = 0; ; attempt += 1) {
      try {
        return await this.#once(input, async () => {}, () => {}, () => {});
      } catch (caught) {
        const error = this.#refused(asConnectorError(caught, "internal"));
        const most = Math.min(MAX_CALL_RETRIES, this.#o.remote?.config.limits.retries_per_call ?? MAX_CALL_RETRIES);
        if (!TRANSIENT.has(error.reason) || attempt >= MAX_READ_RETRIES || this.#retries >= most) throw error;
        // Full jitter above half of the step, and never earlier than the provider asked for.
        const wait = Math.max(error.retryAfterMs ?? 0, BACKOFF_MS * 2 ** attempt * (0.5 + clock.random() / 2));
        if (wait >= deadline.remainingMs) throw error;
        this.#retries += 1;
        await deadline.sleep(wait);
      }
    }
  }

  /** Share only an outstanding read within the same invocation, including its retry and budget accounting. */
  async #readShared(input: BuildInput): Promise<Answer> {
    this.#checkCall();
    const key = digest([input.operation.id, input.target.ref, input.path, input.query, input.page, JSON.stringify(input.body) ?? null]);
    const pending = this.#pendingReads.get(key);
    if (pending) {
      pending.shared = true;
      return structuredClone(await pending.answer);
    }
    const current = { answer: this.#readWithRetries(input), shared: false };
    this.#pendingReads.set(key, current);
    try {
      const answer = await current.answer;
      return current.shared ? structuredClone(answer) : answer;
    } finally {
      this.#pendingReads.delete(key);
    }
  }

  async read(operationId: string, input: OperationInput): Promise<OperationAnswer> {
    const operation = this.#operation(operationId);
    if (operation.mutates) throw new ConnectorError("unsupported_operation");
    const { value, revision, gaps } = await this.#readShared(this.#input(operation, copyOf(input), null));
    return { value, revision, gaps };
  }

  async mutate(operationId: string, given: ChangeInput): Promise<OperationAnswer> {
    const operation = this.#operation(operationId);
    if (!operation.mutates) throw new ConnectorError("unsupported_operation");
    const { authorization, context, ports } = this.#o;
    if (!authorization.approval) throw new ConnectorError("approval_required");
    if (!ports.policy?.beforeChange) throw new ConnectorError("dependency_missing");
    const { observedDigest } = given;
    if (typeof observedDigest !== "string" || !/^[0-9a-f]{64}$/.test(observedDigest)) throw new ConnectorError("request_malformed");
    if (!this.#observed) throw new ConnectorError("state_not_read");
    const input = copyOf(given);
    const built = this.#input(operation, input, null);
    const { steps = null } = this.#o;
    let place: number | null = null;
    const step = digest([context.project, operationId, built.path]);
    if (this.#sentMutations.has(step)) throw new ConnectorError("idempotency_conflict");
    this.#sentMutations.add(step);
    this.#observed = false;
    const change: PendingChange = {
      operationId, target: built.target, observedDigest,
      bodyDigest: input.body === undefined ? null : sha256(JSON.stringify(input.body)),
    };
    const before = this.#mayHaveChanged;
    let sent = false;
    let status: number | null = null;
    try {
      const { value, revision, gaps } = await this.#once(
        built,
        async () => {
          await this.#compareState(change);
          // After policy and not in front of it: policy has to hear of every attempt, and neither relies on the other.
          if (steps) place = stepOf(steps, built.target, { operationId, observedDigest, body: input.body });
        },
        // Set on sending, not on failure: a call that runs out of time ends before the failure arrives here.
        () => {
          sent = this.#mayHaveChanged = true;
          this.#open = { operation: operationId, step: place, stateDigest: change.observedDigest, bodyDigest: change.bodyDigest, outcome: "unknown", provider: null };
        },
        (received) => { status = received; },
      );
      this.#settle("accepted", null);
      return { value, revision, gaps };
    } catch (caught) {
      const error = this.#refused(asConnectorError(caught, "internal"));
      if (!sent) throw error;
      if (status !== null && REFUSED.has(status)) {
        this.#mayHaveChanged = before;
        this.#settle("refused", error);
        throw error;
      }
      this.#settle("unknown", error);
      throw new ConnectorError("mutation_outcome_unknown", { cause: error });
    }
  }

  #settle(outcome: SentChange["outcome"], error: ConnectorError | null): void {
    if (this.#open) this.#changes.push({ ...this.#open, outcome, provider: error?.provider ?? null });
    this.#open = null;
  }

  async list<T>(
    operationId: string,
    given: OperationInput,
    page: Page,
    project: (item: Json) => { readonly key: string; readonly value: T } | null,
  ): Promise<PagedAnswer<T>> {
    const operation = this.#operation(operationId);
    if (operation.mutates) throw new ConnectorError("unsupported_operation");
    const input = copyOf(given);
    const { paging } = operation;
    const size = paging.mode === "none" ? 0 : Math.min(paging.max, Math.max(paging.min, page.limit));
    const binding = digest([this.#o.cursorBinding, operationId, input.target.ref, input.path ?? {}, input.query ?? {},
      JSON.stringify(input.body) ?? null, size]);
    if (paging.mode === "none") {
      // `slice` opens it again. A cursor that is not valid should cost no request.
      if (page.cursor !== undefined) this.#o.sealer.open(page.cursor, binding, this.#o.clock.now());
      const answer = await this.#readShared(this.#input(operation, input, { size, at: null }));
      const kept = new Map<string, T>();
      const gaps = new Set(answer.gaps);
      for (const item of answer.items ?? []) {
        const each = project(item);
        if (!each) continue;
        if (kept.has(each.key)) gaps.add("source_changed");
        else kept.set(each.key, each.value);
      }
      const projected = [...kept.values()];
      const foundGaps = [...gaps].sort();
      if (page.cursor === undefined && projected.length <= page.limit) {
        return { items: projected, coverage: { complete: foundGaps.length === 0, gaps: foundGaps, nextCursor: null } };
      }
      // A cursor describes the authorized projection, including values. An unrelated provider row cannot change it.
      const revision = sha256(JSON.stringify([...kept]));
      const { items, coverage } = this.slice(projected, page, revision, binding);
      return { items, coverage: { ...coverage, gaps: foundGaps, complete: coverage.complete && foundGaps.length === 0 } };
    }

    const { sealer, clock } = this.#o;
    let position: Position = page.cursor === undefined ? START : sealer.open(page.cursor, binding, clock.now());
    const items: T[] = [];
    const keys = new Set<string>();
    const priorKeys = new Set(position.recent ?? []);
    const gaps = new Set<string>();
    let next: Position | null = null;
    let scanned = 0;

    for (let pages = 0; ; pages += 1) {
      if (pages >= MAX_PAGES) {
        gaps.add("page_limit");
        next = position;
        break;
      }
      if (scanned >= MAX_SCANNED_RECORDS) {
        gaps.add("record_limit");
        next = position;
        break;
      }
      let answer: Answer;
      try {
        answer = await this.#readShared(this.#input(operation, input, { size, at: position.at }));
      } catch (caught) {
        const error = asConnectorError(caught, "internal");
        // What was already read is still true. Only a passing fault may shorten a list; a refusal may not.
        if (pages === 0 || !(TRANSIENT.has(error.reason) || error.reason === "budget_exhausted")) throw error;
        gaps.add("later_pages_missing");
        next = position;
        break;
      }
      answer.gaps.forEach((gap) => gaps.add(gap));
      const list = answer.items ?? [];
      if (position.skip > 0 && position.pageMark !== sha256(JSON.stringify(list))) throw new ConnectorError("source_changed");
      const mark = answer.total === null ? null : String(answer.total);
      if (position.mark !== null && mark !== null && position.mark !== mark) gaps.add("source_changed");
      position = { ...position, mark: position.mark ?? mark };
      if (answer.pages !== undefined) {
        if (position.pageCount === undefined) position = { ...position, pageCount: answer.pages };
        else if (position.pageCount !== answer.pages) gaps.add("source_changed");
      }

      let index = position.skip;
      for (; index < list.length && items.length < page.limit && scanned < MAX_SCANNED_RECORDS; index += 1) {
        scanned += 1;
        const each = project(list[index] ?? null);
        if (!each) continue;
        if (keys.has(each.key) || (priorKeys.size > 0 && priorKeys.has(sha256(each.key).slice(0, 16)))) {
          gaps.add("source_changed");
        } else {
          keys.add(each.key);
          items.push(each.value);
        }
      }
      if (index < list.length) {
        if (scanned >= MAX_SCANNED_RECORDS) gaps.add("record_limit");
        next = { ...position, skip: index, pageMark: sha256(JSON.stringify(list)) };
        break;
      }

      const read = position.read + list.length;
      let at: string | null;
      if (answer.next !== undefined) at = answer.next;
      else if (answer.pages !== undefined) {
        const requested = Number(position.at ?? "1");
        if ((list.length === 0 && requested < answer.pages) || (list.length > 0 && requested > answer.pages)) {
          gaps.add("source_changed");
        }
        at = requested < answer.pages && list.length > 0 ? String(requested + 1) : null;
      } else if (list.length === 0 || read === answer.total) at = null;
      else at = String(Number(position.at ?? "1") + 1);
      if (answer.total !== null && (read > answer.total || (at === null && read < answer.total))) {
        gaps.add("source_changed");
      }
      if (at === null) break;
      if (answer.next !== undefined) {
        const seen = [...position.seen, sha256(at).slice(0, 16)];
        if (new Set(seen).size !== seen.length) {
          gaps.add("repeated_cursor");
          break;
        }
        // The list keeps the size of our own cursor bounded. Loops longer than this still end at the page limit.
        position = { ...position, seen: seen.slice(-64) };
      }
      position = { ...position, at, skip: 0, read, pageMark: null };
      if (items.length >= page.limit) {
        next = position;
        break;
      }
    }
    let nextCursor: string | null = null;
    if (next) {
      const currentKeys = [...keys].slice(-CURSOR_RECENT_KEYS).map((key) => sha256(key).slice(0, 16));
      const recent = [...new Set([...priorKeys, ...currentKeys])].slice(-CURSOR_RECENT_KEYS);
      const sealed = sealer.seal({ ...next, recent }, binding, clock.now());
      if (Cursor.safeParse(sealed).success) nextCursor = sealed;
      else gaps.add("later_pages_missing");
    }
    return {
      items,
      coverage: {
        complete: next === null && gaps.size === 0,
        gaps: [...gaps].sort(),
        nextCursor,
      },
    };
  }

  slice<T>(items: readonly T[], page: Page, revision: string, binding = digest([this.#o.cursorBinding, "local"])): PagedAnswer<T> {
    const { sealer, clock } = this.#o;
    const position = page.cursor === undefined ? { ...START, mark: revision } : sealer.open(page.cursor, binding, clock.now());
    if (position.mark !== revision) throw new ConnectorError("source_changed");
    const end = position.skip + page.limit;
    const nextCursor = end < items.length ? sealer.seal({ ...position, skip: end }, binding, clock.now()) : null;
    return { items: items.slice(position.skip, end), coverage: { complete: nextCursor === null, gaps: [], nextCursor } };
  }
}
