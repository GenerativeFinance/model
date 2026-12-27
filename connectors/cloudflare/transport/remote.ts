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
import { systemClock, timestamp } from "./clock.ts";
import { DOCUMENTS } from "./providers/graphql.ts";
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

export interface CanaryRequest {
  readonly operation: string;
  readonly at: string;
  readonly outcome: "answered" | "redirect_refused" | "too_large" | "interrupted" | "failed";
  readonly status: number | null;
  readonly bytes: number;
  readonly duration_ms: number;
  /** Null when the answer did not arrive in full. */
  readonly response_digest: string | null;
  readonly rate_remaining: number | null;
}
export interface CanaryEvidence {
  readonly contract: "gefi.cloudflare.canary-evidence.v1";
  readonly integration: Integration;
  /** Always false. A person decides about qualification, with this as one input. */
  readonly qualifies: false;
  readonly config_digest: string;
  readonly authorization_ref: string | null;
  readonly registry: string;
  readonly api_version: string;
  readonly requests: readonly CanaryRequest[];
  /** Calls that were refused before anything was sent, by reason. */
  readonly refused: Readonly<Record<string, number>>;
  /** Set when the provider ended the canary: every later request is refused. */
  readonly stopped: Reason | null;
}

/** One path argument as our own code writes it: a colon is the only character that it encodes. */
const SEGMENT = "(?:[A-Za-z0-9_.-]|%3A)+";
/** Only the reviewed arguments of the operation, each once, and a page no larger than reviewed. */
function queryAllowed({ query, paging }: Operation, url: URL): boolean {
  const names = [...url.searchParams.keys()];
  if (new Set(names).size !== names.length) return false;
  const known = new Set(query);
  if (paging.mode !== "none") {
    known.add(paging.sizeKey).add(paging.mode === "token" ? "page_token" : paging.mode);
    const size = url.searchParams.get(paging.sizeKey);
    if (size !== null && !(/^\d{1,4}$/.test(size) && Number(size) >= paging.min && Number(size) <= paging.max)) return false;
  }
  return names.every((name) => known.has(name));
}

const HEADERS = new Set(["accept", "api-version", "content-type", "authorization"]);
const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

export class RemoteReads implements TransportPort {
  readonly integration: Integration;
  readonly config: CanaryConfig;
  readonly #network: NetworkPort;
  readonly #clock: Clock;
  readonly #allowed: ReadonlySet<string>;
  readonly #requests: CanaryRequest[] = [];
  readonly #refused = new Map<string, number>();
  readonly #forbidden = new Set<string>();
  #sent = 0;
  #stopped: Reason | null = null;

  /** Throws when the configuration is not valid. A configuration that is off gives a transport that refuses everything. */
  constructor(config: unknown, network: NetworkPort, clock: Clock = systemClock) {
    const parsed = CanaryConfig.safeParse(config);
    if (!parsed.success) throw new TypeError("the canary configuration is not valid");
    this.config = Object.freeze(parsed.data);
    this.integration = network.integration;
    this.#network = network;
    this.#clock = clock;
    this.#allowed = new Set(parsed.data.operations);
  }

  /** The reason why this operation would be refused now, or null. Asked before a credential is fetched. */
  refusal(operationId: string): Reason | null {
    const { enabled, authorization, limits } = this.config;
    const now = this.#clock.now();
    if (!enabled || !authorization) return "remote_disabled";
    if (now < Date.parse(authorization.starts_at) || now >= Date.parse(authorization.expires_at)) return "remote_disabled";
    if (!this.#allowed.has(operationId) || !isEligible(OPERATIONS.get(operationId))) return "remote_disabled";
    if (this.#stopped) return this.#stopped;
    if (this.#forbidden.has(operationId)) return "provider_forbidden";
    return this.#sent >= limits.requests ? "budget_exhausted" : null;
  }

  async send(request: ProviderRequest, signal: AbortSignal): Promise<ProviderResponse> {
    const reason = this.refusal(request.operationId) ?? (this.#inScope(request) ? null : "resource_not_assigned");
    if (reason) return this.#refuse(reason);
    const headers = Object.fromEntries(Object.entries(request.headers).filter(([name]) => HEADERS.has(name)));
    if (!/^Bearer [A-Za-z0-9._~+/=-]{8,512}$/.test(headers["authorization"] ?? "")) return this.#refuse("dependency_failed");

    const { limits } = this.config;
    const startedAt = this.#clock.now();
    const timeout = new AbortController();
    const cancel = this.#clock.after(limits.timeout_ms, () => timeout.abort(new ConnectorError("provider_unavailable")));
    const both = AbortSignal.any([signal, timeout.signal]);
    const note = (outcome: CanaryRequest["outcome"], status: number | null, bytes: number, response: string | null, remaining: number | null) => {
      cancel();
      this.#requests.push({
        operation: request.operationId, at: timestamp(startedAt), outcome, status, bytes, duration_ms: this.#clock.now() - startedAt, response_digest: response, rate_remaining: remaining,
      });
    };
    this.#sent += 1;
    let response: ProviderResponse;
    try {
      response = await abortable(this.#network.fetch(request.url, { method: request.method, headers, body: request.body, signal: both }), both);
    } catch (error) {
      note("failed", null, 0, null, null);
      // The original error may quote the request with its credential, so it is not passed on.
      throw error instanceof ConnectorError ? error : new ConnectorError("provider_unavailable");
    }
    const { status } = response;
    const received = Object.fromEntries(Object.entries(response.headers).map(([name, value]) => [name.toLowerCase(), value]));
    const { remaining } = readRateHeaders(received, this.#clock.now());
    const drop = () => void Promise.resolve(response.body[Symbol.asyncIterator]().return?.()).catch(() => undefined);
    if (status === 0 || (status >= 300 && status < 400)) {
      // This API has no reason to redirect. Whatever answers is not what was reviewed.
      this.#stopped = "provider_schema_changed";
      note("redirect_refused", status, 0, null, remaining);
      drop();
      throw new ConnectorError("provider_schema_changed");
    }
    if (status === 401) this.#stopped = "provider_unauthenticated";
    if (status === 403) this.#forbidden.add(request.operationId);
    if (Number(received["content-length"] ?? 0) > limits.response_bytes) {
      note("too_large", status, 0, null, remaining);
      drop();
      throw new ConnectorError("response_too_large");
    }

    const body = async function* () {
      const hash = createHash("sha256");
      let bytes = 0;
      let outcome: CanaryRequest["outcome"] = "interrupted";
      const source = response.body[Symbol.asyncIterator]();
      try {
        for (;;) {
          const next = await abortable(source.next(), both);
          if (next.done) break;
          bytes += next.value.byteLength;
          if (bytes > limits.response_bytes) {
            outcome = "too_large";
            throw new ConnectorError("response_too_large");
          }
          hash.update(next.value);
          yield next.value;
        }
        outcome = "answered";
      } finally {
        note(outcome, status, bytes, outcome === "answered" ? hash.digest("hex") : null, remaining);
        if (outcome !== "answered") void Promise.resolve(source.return?.()).catch(() => undefined);
      }
    };
    return { status, headers: received, body: body() };
  }

  get evidence(): CanaryEvidence {
    return {
      contract: "gefi.cloudflare.canary-evidence.v1", integration: this.integration, qualifies: false, config_digest: digest(this.config as unknown as Json),
      authorization_ref: this.config.authorization?.ref ?? null, registry: REGISTRY_DIGEST, api_version: API_VERSION,
      requests: [...this.#requests], refused: Object.fromEntries([...this.#refused].sort(([a], [b]) => (a < b ? -1 : 1))), stopped: this.#stopped,
    };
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
    const document = DOCUMENTS[request.operationId];
    try {
      const { query, variables, ...rest } = JSON.parse(Buffer.from(request.body ?? []).toString("utf8")) as { query: unknown; variables: { tag?: unknown } };
      const tag = String(variables.tag);
      return document !== undefined && query === document.text && Object.keys(rest).length === 0 &&
        (document.scope === "zone" ? this.config.zone_ids.includes(tag) : tag === this.config.account_id);
    } catch {
      return false;
    }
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
