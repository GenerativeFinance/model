/**
 * Read-only requests to the real Cloudflare API, off by default. A host turns them on with a `CanaryConfig` that a person
 * has authorized for one account, a list of operations, a number of requests and a short time. Nothing here can change
 * anything: an operation that writes is not eligible, whatever the configuration says.
 */
import { createHash } from "node:crypto";
import { z } from "zod";
import { digest } from "../contracts/v1/canonical.ts";
import type { Json } from "../contracts/v1/canonical.ts";
import { ConnectorError } from "../contracts/v1/errors.ts";
import type { Reason } from "../contracts/v1/errors.ts";
import type { Clock, Integration, ProviderRequest, ProviderResponse, TransportPort } from "../contracts/v1/ports.ts";
import { ApprovalRef, Label, Timestamp, unique } from "../contracts/v1/primitives.ts";
import { API_BASE, API_ORIGIN, API_VERSION, OPERATIONS, REGISTRY_DIGEST } from "../registry/registry.ts";
import type { Operation } from "../registry/registry.ts";
import { spent, VolatileLedger } from "./canary.ts";
import { contentLength, discard, MAX_BODY_CHUNKS, mediaType } from "./body.ts";
import type { CanaryKey, CanaryLedger, CanaryOutcome, CanaryRequest, CanaryUsage } from "./canary.ts";
import { systemClock, timestamp } from "./clock.ts";
import { reviewedGraphqlScope } from "./providers/graphql.ts";
import { readRateHeaders } from "./ratelimit.ts";

/** What a canary may ever use: supported reads of metadata inside one account, and the check of its own token. */
export const isEligible = (operation: Operation | undefined): operation is Operation =>
  operation !== undefined && operation.state === "supported" && !operation.mutates &&
  (operation.privilege === "R" || operation.id === "accounts.tokens.verify") &&
  ((operation.audience === "rest" && operation.method === "GET" && (/\{(?:account|zone)_id\}/.test(operation.path) || operation.id === "zones.list")) ||
    operation.audience === "graphql");
export const ELIGIBLE: readonly string[] = [...OPERATIONS.values()].filter(isEligible).map((operation) => operation.id).sort();

const HOUR_MS = 3_600_000;
const Id = z.string().regex(/^[0-9a-f]{32}$/);
export const CanaryConfig = z
  .strictObject({
    contract: z.literal("gefi.cloudflare.canary.v1"),
    enabled: z.boolean(),
    environment: z.literal("dev"),
    authorization: z
      .strictObject({ ref: ApprovalRef, approved_by: Label.min(1), starts_at: Timestamp, expires_at: Timestamp })
      .refine(({ starts_at, expires_at }) => {
        const span = Date.parse(expires_at) - Date.parse(starts_at);
        return span > 0 && span <= 24 * HOUR_MS;
      }, "must last at most 24 hours")
      .nullable(),
    account_id: Id.nullable(),
    zone_ids: unique(Id, 0, 20),
    operations: unique(z.string().refine((id) => isEligible(OPERATIONS.get(id)), "not an eligible read"), 1, ELIGIBLE.length),
    limits: z.strictObject({
      requests: z.number().int().min(1).max(500),
      retries_per_call: z.number().int().min(0).max(4),
      timeout_ms: z.number().int().min(100).max(15_000),
      response_bytes: z.number().int().min(1024).max(8 * 1024 * 1024),
    }),
  })
  .refine((config) => !config.enabled || (config.authorization !== null && config.account_id !== null), "an enabled canary needs an authorization and an account");
export type CanaryConfig = z.infer<typeof CanaryConfig>;

/** One exchange without redirects. `integration` says whether it leaves the machine. */
export interface NetworkPort {
  readonly integration: Integration;
  fetch(
    url: string,
    init: { readonly method: string; readonly headers: Readonly<Record<string, string>>; readonly body: Uint8Array | null; readonly signal: AbortSignal },
  ): Promise<ProviderResponse>;
}
/** The only code in this package that opens a connection. */
export const httpsNetwork = (): NetworkPort => ({
  integration: "live",
  fetch: async (url, { method, headers, body, signal }) => {
    const response = await fetch(url, {
      method, headers, body, signal, redirect: "manual", credentials: "omit", referrerPolicy: "no-referrer",
    });
    return { status: response.status, headers: Object.fromEntries(response.headers), body: (response.body ?? (async function* () {})()) as AsyncIterable<Uint8Array> };
  },
});

export interface CanaryEvidence {
  readonly contract: "gefi.cloudflare.canary-evidence.v1";
  readonly integration: Integration;
  /** Always false. A person decides about qualification, with this as one input. */
  readonly qualifies: false;
  readonly config_digest: string;
  readonly authorization_ref: string | null;
  readonly registry: string;
  readonly api_version: string;
  /** Every reserved request of the authorization, also those of earlier clients when the ledger is durable. */
  readonly requests: readonly CanaryRequest[];
  readonly request_limit: number;
  /** Calls that this client refused before anything was sent, by reason. */
  readonly refused: Readonly<Record<string, number>>;
  /** Set when the canary ended for good, or when its ledger gives no answer: every later request is refused. */
  readonly stopped: Reason | null;
}

/** One path argument as our own code writes it: a colon is the only character that it encodes. */
const SEGMENT = "(?:[A-Za-z0-9_.-]|%3A)+";
/** Only the reviewed arguments of the operation, each once, and a page no larger than reviewed. */
function queryAllowed({ query, paging, requiredQuery }: Operation, url: URL): boolean {
  const names = [...url.searchParams.keys()];
  if (new Set(names).size !== names.length) return false;
  const known = new Set(query);
  if (paging.mode !== "none") {
    const key = paging.mode === "token" ? "page_token" : paging.mode;
    known.add(paging.sizeKey).add(key);
    const at = url.searchParams.get(key);
    if (at !== null && (paging.mode === "page" ? !/^[1-9]\d{0,14}$/.test(at) : !at.length || at.length > 4096)) return false;
    const size = url.searchParams.get(paging.sizeKey);
    if (size !== null && !(/^\d{1,4}$/.test(size) && Number(size) >= paging.min && Number(size) <= paging.max)) return false;
  }
  return names.every((name) => known.has(name)) && requiredQuery.every((name) => url.searchParams.has(name));
}

const HEADERS = new Set(["accept", "api-version", "content-type", "authorization"]);
const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

export class RemoteReads implements TransportPort {
  readonly integration: Integration;
  readonly config: CanaryConfig;
  readonly #network: NetworkPort;
  readonly #clock: Clock;
  readonly #allowed: ReadonlySet<string>;
  readonly #ledger: CanaryLedger | null;
  readonly #key: CanaryKey | null;
  readonly #refused = new Map<string, number>();
  /** Set when the end of a request could not be recorded. This client then sends nothing more. */
  #broken = false;

  /**
   * Throws when the configuration is not valid. A configuration that is off gives a transport that refuses everything,
   * and so does the real network without a durable ledger. A rehearsal without a ledger counts for this client only.
   */
  constructor(config: unknown, network: NetworkPort, clock: Clock = systemClock, ledger?: CanaryLedger) {
    const parsed = CanaryConfig.safeParse(config);
    if (!parsed.success) throw new TypeError("the canary configuration is not valid");
    Object.freeze(parsed.data.operations);
    Object.freeze(parsed.data.zone_ids);
    Object.freeze(parsed.data.authorization);
    Object.freeze(parsed.data.limits);
    this.config = Object.freeze(parsed.data);
    this.integration = network.integration;
    this.#network = network;
    this.#clock = clock;
    this.#allowed = new Set(parsed.data.operations);
    this.#ledger = ledger ?? (network.integration === "mock" ? new VolatileLedger() : null);
    const { authorization } = parsed.data;
    this.#key = authorization && { ref: authorization.ref, config: digest(parsed.data as unknown as Json), registry: REGISTRY_DIGEST, integration: network.integration };
  }

  /** Inspect without writing by default. An attempt to send records expiry before any credential is fetched. */
  refusal(operationId: string, recordExpiry = false): Reason | null {
    return this.#localRefusal(operationId, recordExpiry) ?? attempt(() => {
      const [ledger, key, limit] = [this.#ledger!, this.#key!, this.config.limits.requests];
      return ledger.refusal ? ledger.refusal(key, limit, operationId) : spent(ledger.usage(key), limit, operationId);
    });
  }

  #localRefusal(operationId: string, recordExpiry: boolean): Reason | null {
    const { enabled, authorization } = this.config;
    const now = this.#clock.now();
    if (!enabled || !authorization) return "remote_disabled";
    if (now < Date.parse(authorization.starts_at)) return "remote_disabled";
    if (now >= Date.parse(authorization.expires_at)) return (recordExpiry ? this.#expire() : null) ?? "remote_disabled";
    if (!this.#allowed.has(operationId) || !isEligible(OPERATIONS.get(operationId))) return "remote_disabled";
    const ledger = this.#ledger;
    if (ledger === null || (this.integration !== "mock" && ledger.durable !== true)) return "dependency_missing";
    if (this.#broken) return "audit_failed";
    return null;
  }

  /** Whether the record of this canary outlives the process. */
  get durable(): boolean {
    return this.#ledger?.durable === true;
  }

  async send(request: ProviderRequest, signal: AbortSignal): Promise<ProviderResponse> {
    if (signal.aborted) return this.#refuse("cancelled");
    const startedAt = this.#clock.now();
    const reason = this.#localRefusal(request.operationId, true) ?? (this.#inScope(request) ? null : "resource_not_assigned");
    if (reason) return this.#refuse(reason);
    const headers = Object.fromEntries(Object.entries(request.headers).filter(([name]) => HEADERS.has(name)));
    if (!/^Bearer [A-Za-z0-9._~+/=-]{8,512}$/.test(headers["authorization"] ?? "")) return this.#refuse("dependency_failed");

    const { limits } = this.config;
    const endsAt = startedAt + limits.timeout_ms;
    const beforeReserve = this.#clock.now();
    if (beforeReserve >= endsAt) return this.#refuse("provider_unavailable");
    // Reserve is the authoritative admission check. The gateway may already have read the ledger before requesting
    // credentials. Do not read the entire history again here; another process could change it before reservation.
    const [ledger, key] = [this.#ledger!, this.#key!];
    let reservation = 0;
    const refused = attempt(() => {
      reservation = ledger.reserve(key, limits.requests, request.operationId, timestamp(beforeReserve));
      return Number.isSafeInteger(reservation) && reservation > 0 ? null : "dependency_failed";
    });
    if (refused) return this.#refuse(refused);
    let cancel = () => {};
    const note = (outcome: CanaryOutcome, status: number | null, bytes: number, response: string | null, remaining: number | null) => {
      cancel();
      this.#record(() => ledger.settle(key, reservation, {
        outcome, status, bytes, duration_ms: this.#clock.now() - startedAt, response_digest: response, rate_remaining: remaining,
      }));
    };
    let response: ProviderResponse;
    // SQLite can wait for another process. A reservation still counts if the call expired or was cancelled while waiting.
    const dispatchAt = this.#clock.now();
    const expired = dispatchAt >= Date.parse(this.config.authorization!.expires_at);
    if (expired || signal.aborted || dispatchAt >= endsAt) {
      note("failed", null, 0, null, null);
      return this.#refuse(expired ? this.#expire() ?? "remote_disabled" : signal.aborted ? "cancelled" : "provider_unavailable");
    }
    const timeout = new AbortController();
    cancel = this.#clock.after(endsAt - dispatchAt, () => timeout.abort(new ConnectorError("provider_unavailable")));
    const both = AbortSignal.any([signal, timeout.signal]);
    try {
      const pending = this.#network.fetch(request.url, { method: request.method, headers, body: request.body, signal: both });
      response = await abortable(pending.then((answer) => {
        if (both.aborted) discard(answer.body[Symbol.asyncIterator]());
        return answer;
      }), both);
    } catch (error) {
      note("failed", null, 0, null, null);
      // The original error may quote the request with its credential, so it is not passed on.
      throw error instanceof ConnectorError ? error : new ConnectorError("provider_unavailable");
    }
    const { status } = response;
    const received = Object.fromEntries(Object.entries(response.headers).map(([name, value]) => [name.toLowerCase(), value]));
    const { remaining } = readRateHeaders(received, this.#clock.now());
    const drop = () => discard(response.body[Symbol.asyncIterator]());
    if (status !== 0 && (!Number.isInteger(status) || status < 200 || status > 599)) {
      drop();
      note("failed", null, 0, null, remaining);
      throw new ConnectorError("provider_schema_changed");
    }
    if (status === 0 || (status >= 300 && status < 400)) {
      // This API has no reason to redirect. Whatever answers is not what was reviewed.
      drop();
      this.#record(() => ledger.stop(key, "provider_schema_changed"));
      note("redirect_refused", status, 0, null, remaining);
      throw new ConnectorError("provider_schema_changed");
    }
    if (status === 401) this.#record(() => ledger.stop(key, "provider_unauthenticated"));
    const length = contentLength(received);
    if (length !== null && length > limits.response_bytes) {
      drop();
      note("too_large", status, 0, null, remaining);
      throw new ConnectorError("response_too_large");
    }

    const body = async function* () {
      const hash = createHash("sha256");
      let bytes = 0;
      let fragments = 0;
      let outcome: CanaryOutcome = "interrupted";
      const source = response.body[Symbol.asyncIterator]();
      try {
        for (;;) {
          const next = await abortable(source.next(), both);
          if (next.done) break;
          bytes += next.value.byteLength;
          if (bytes > limits.response_bytes || ++fragments > MAX_BODY_CHUNKS) {
            outcome = "too_large";
            throw new ConnectorError("response_too_large");
          }
          hash.update(next.value);
          yield next.value;
        }
        // Fetch may already have decompressed the payload. Only enforce completeness on identity bodies.
        if (length !== null && !received["content-encoding"] && length !== bytes) {
          throw new ConnectorError("response_interrupted");
        }
        outcome = "answered";
      } finally {
        if (outcome !== "answered") discard(source);
        note(outcome, status, bytes, outcome === "answered" ? hash.digest("hex") : null, remaining);
      }
    };
    return { status, headers: received, body: body() };
  }

  get evidence(): CanaryEvidence {
    let usage: CanaryUsage = { requests: [], stopped: null };
    const failed = this.#key && this.#ledger && attempt(() => {
      usage = this.#ledger!.usage(this.#key!);
      return null;
    });
    return {
      contract: "gefi.cloudflare.canary-evidence.v1", integration: this.integration, qualifies: false, config_digest: digest(this.config as unknown as Json),
      authorization_ref: this.config.authorization?.ref ?? null, registry: REGISTRY_DIGEST, api_version: API_VERSION,
      requests: usage.requests, request_limit: this.config.limits.requests, refused: Object.fromEntries([...this.#refused].sort(([a], [b]) => (a < b ? -1 : 1))), stopped: failed || usage.stopped || (this.#broken ? "audit_failed" : null),
    };
  }

  #record(write: () => void): void {
    try {
      write();
    } catch {
      this.#broken = true;
      throw new ConnectorError("audit_failed");
    }
  }

  #expire(): Reason | null {
    const { durable } = this;
    if (!this.#key || !this.#ledger || (!durable && this.integration !== "mock")) return null;
    return attempt(() => {
      this.#record(() => this.#ledger!.stop(this.#key!, "remote_disabled"));
      return null;
    });
  }

  #refuse(reason: Reason): never {
    this.#refused.set(reason, (this.#refused.get(reason) ?? 0) + 1);
    throw new ConnectorError(reason);
  }

  /** The finished request against the configuration, independent of the code that built it. */
  #inScope(request: ProviderRequest): boolean {
    const operation = OPERATIONS.get(request.operationId)!;
    const { account_id: account, zone_ids: zones } = this.config;
    if ((request.headers["api-version"] ?? API_VERSION) !== API_VERSION) return false;
    if (!account || request.method !== operation.method || request.audience !== operation.audience) return false;
    let url: URL;
    try {
      url = new URL(request.url);
    } catch {
      return false;
    }
    if (url.origin !== API_ORIGIN || url.username || url.password || url.hash || url.href !== request.url) return false;
    if (operation.audience === "graphql") return url.href === `${API_BASE}/graphql` && this.#queryInScope(request);
    if (request.body !== null) return false;
    // `/zones` is the one list that is not inside an account by its path.
    const listed = url.searchParams.getAll("account.id");
    if (operation.id === "zones.list" ? listed.length !== 1 || listed[0] !== account : listed.length > 0) return false;
    if (!queryAllowed(operation, url)) return false;
    const pattern = operation.path.split(/(\{[a-z_]+\})/).map((part) =>
      part === "{account_id}" ? account : part === "{zone_id}" ? `(?:${zones.join("|") || "(?!)"})` : part.startsWith("{") ? SEGMENT : escape(part)).join("");
    return new RegExp(`^${escape(new URL(API_BASE).pathname)}${pattern}$`).test(url.pathname) && !url.pathname.includes("..");
  }

  #queryInScope(request: ProviderRequest): boolean {
    if (!request.body || mediaType(request.headers) !== "application/json" || request.body.byteLength > 4096) return false;
    try {
      const scope = reviewedGraphqlScope(request.operationId, Buffer.from(request.body));
      return scope !== null && (scope.scope === "zone"
        ? this.config.zone_ids.includes(scope.tag)
        : scope.tag === this.config.account_id);
    } catch {
      return false;
    }
  }
}

/** A ledger that fails has not allowed anything. Its own message may name a path and is not passed on. */
function attempt(ask: () => Reason | null): Reason | null {
  try {
    return ask();
  } catch (error) {
    return error instanceof ConnectorError ? error.reason : "dependency_failed";
  }
}

/** A network that ignores its signal must not hold the call. */
function abortable<T>(work: Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const stop = () => reject(signal.reason instanceof ConnectorError ? signal.reason : new ConnectorError("cancelled"));
    if (signal.aborted) {
      work.catch(() => undefined);
      return stop();
    }
    signal.addEventListener("abort", stop, { once: true });
    work.then(resolve, reject).finally(() => signal.removeEventListener("abort", stop));
  });
}
