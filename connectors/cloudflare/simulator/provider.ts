/**
 * Deterministic in-memory Cloudflare. It opens no socket and has no fallback: anything unregistered is refused.
 *
 * `send` takes the parts of an HTTP request and returns raw status, headers and bytes, so a real transport can be
 * swapped in at the same place. Time is simulated and only moves when a call or a test moves it.
 */

import { createHash } from 'node:crypto';
import schema from '../registry/operations/snapshot.v1.json' with { type: 'json' };
import { isWrite, OPERATIONS, PROTOCOLS, type Operation } from './operations.ts';
import { createWorld, EPOCH, fakeId, fakeUuid, INJECTION, sha256, type Json, type JsonObject, type Resource, type Token, type World } from './world.ts';

export interface ProviderRequest {
  readonly method: string;
  readonly url: string;
  readonly token: string;
  readonly headers?: Readonly<Record<string, string>>;
  readonly body?: string | Uint8Array;
  readonly signal?: AbortSignal;
}
export interface ProviderResponse {
  readonly status: number;
  readonly headers: Readonly<Record<string, string>>;
  readonly body: Uint8Array;
  /** When set, the body holds only the bytes received before delivery stopped. */
  readonly delivery?: 'interrupted' | 'stalled';
}

/** All of them by name. A scenario with any other name is refused, because it would pass for a fault that never came. */
export const FAULT_KINDS: readonly FaultKind[] = [
  'rate_limited', 'server_error', 'connection_reset', 'lost_acknowledgement', 'partial_apply', 'timeout', 'malformed', 'wrong_type',
  'missing_result', 'cursor_loop', 'token_expired', 'graphql_partial', 'clock_skew', 'body_interrupted', 'body_stalled',
];
export type FaultKind =
  | 'rate_limited' // 429 with Retry-After
  | 'server_error' // 503, nothing applied
  | 'connection_reset' // no response, nothing applied
  | 'lost_acknowledgement' // no response, but the write was applied
  | 'partial_apply' // half of the fields were applied, then 500
  | 'timeout' // no response until the caller gives up
  | 'malformed' // 200 with a truncated body
  | 'wrong_type' // 200 with HTML
  | 'missing_result' // envelope without `result`
  | 'cursor_loop' // the next cursor repeats
  | 'token_expired' // the token expires now
  | 'graphql_partial' // data together with errors
  | 'clock_skew' // the Date header is a day off
  | 'body_interrupted' // headers and a body prefix, then the stream errors
  | 'body_stalled'; // headers and a body prefix, then no more bytes until interrupted
export interface Fault {
  readonly kind: FaultKind;
  /** Operation id, or `*`. */
  readonly operation: string;
  /** First matching call that is affected, counted from 1. */
  readonly from?: number;
  readonly times?: number;
}
export interface Scenario {
  readonly name: string;
  readonly seed: number;
  readonly faults?: readonly Fault[];
  /** How long reads keep returning the state from before a write. */
  readonly replicaLagMs?: number;
  readonly requestsPerFiveMinutes?: number;
  readonly extraScripts?: number;
  /** Contract drift: retired operations, new required query keys, or a changed permission. */
  readonly drift?: {
    readonly retired?: readonly string[];
    readonly requiredQuery?: Readonly<Record<string, string>>;
    readonly permission?: Readonly<Record<string, string>>;
  };
}

/** The request never reached a registered operation. This is a bug in the caller, never a provider answer. */
export class UnregisteredOperation extends Error {
  readonly code = 'unregistered_operation';
}
/** No response arrived. For a write the effect is unknown to the caller; `provider.effects` holds the truth. */
export class NoResponse extends Error {
  readonly code = 'no_response';
}

export interface Effect { readonly at: number; readonly operation: string; readonly target: string; readonly complete: boolean }
export interface CallRecord {
  readonly at: number; readonly operation: string; readonly status: number | null;
  /** This particular delivery failed or was deliberately corrupted. */
  readonly unusable: boolean;
  readonly requestBytes: number; readonly responseBytes: number; readonly requestDigest: string;
}

const API = 'https://api.cloudflare.com/client/v4';
const encoder = new TextEncoder();
const decoder = new TextDecoder('utf-8', { fatal: true });

class ProviderError extends Error {
  readonly status: number;
  readonly code: number;
  constructor(status: number, code: number, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

/** Query parameters in Cloudflare's published schema. One that is real but not simulated is a gap here, not a mistake of the caller. */
const shape = (method: string, path: string): string => `${method} ${path.replace(/\{\w+\}/g, '{}')}`;
const PUBLISHED = new Map(schema.operations.map((row) => [shape(row.method, row.path), new Set<string>(row.query.map((item) => item.name))]));
/** Only the newest uploads can be deployed, at most two at once. Wrangler 4 has the same two limits. */
const DEPLOYABLE = 100;
const SPLIT = 2;

const patternOf = (operation: Operation): RegExp =>
  new RegExp(`^${operation.path.replace(/\{(\w+)\}/g, '(?<$1>[^/]+)')}$`);

const ID_FIELD: Readonly<Record<string, string>> = { d1: 'uuid', queues: 'queue_id', consumers: 'consumer_id', r2: 'name' };
const REQUIRED: Readonly<Record<string, readonly string[]>> = {
  d1: ['name'], r2: ['name'], kv: ['title'], queues: ['queue_name'], consumers: ['script_name', 'type'],
  dns: ['type', 'name', 'content'], routes: ['pattern'], domains: ['hostname', 'service', 'zone_id'],
};
/** The leaf id of a path is the resource. Every other id except account and zone is its parent. */
const PARENTED = new Set(['versions', 'deployments', 'builds', 'pages_deployments', 'kv_keys', 'consumers']);

export class SimulatedProvider {
  readonly world: World;
  readonly effects: Effect[] = [];
  readonly calls: CallRecord[] = [];
  readonly refusals: string[] = [];
  readonly scenario: Scenario;
  #now = EPOCH;
  #sequence = 0;
  /** Which secret changed with which version. A return to an older version needs `force`. */
  readonly #secrets: { readonly account: string; readonly script: string; readonly name: string; readonly number: number }[] = [];
  #random: number;
  readonly #seen = new Map<Fault, number>();
  readonly #routes: readonly (Operation & { readonly pattern: RegExp })[];

  constructor(scenario: Scenario) {
    for (const { kind, operation } of scenario.faults ?? []) {
      if (!FAULT_KINDS.includes(kind)) throw new Error(`the simulator has no fault ${kind}`);
      if (operation !== '*' && ![...OPERATIONS, ...PROTOCOLS].some((each) => each.id === operation)) throw new Error(`the simulator has no operation ${operation}`);
    }
    this.scenario = scenario;
    this.world = createWorld(scenario.extraScripts ?? 0);
    this.#random = scenario.seed >>> 0 || 1;
    const retired = new Set(scenario.drift?.retired ?? []);
    this.#routes = OPERATIONS.filter((operation) => !retired.has(operation.id)).map((operation) => ({
      ...operation, pattern: patternOf(operation),
      permission: scenario.drift?.permission?.[operation.id] ?? operation.permission,
    }));
  }

  now(): number { return this.#now; }
  advance(ms: number): void { this.#now += ms; }

  /** `permissions` are provider labels. An unconfirmed operation needs the explicit `unconfirmed:<id>` label. */
  issueToken(name: string, grant: { permissions: readonly string[]; accounts: readonly string[]; zones?: readonly string[]; expiresAt?: number; kind?: 'account' | 'user' }): string {
    const token = `sim-token-${name}`;
    this.world.tokens.set(token, {
      permissions: new Set(grant.permissions), accounts: new Set(grant.accounts), zones: new Set(grant.zones ?? []),
      expiresAt: grant.expiresAt ?? null, kind: grant.kind ?? 'account', status: 'active',
    });
    return token;
  }

  /** What really exists, for a test to compare with. Never available to the connector. */
  truth(collection: string, id: string, account?: string): JsonObject | undefined {
    return this.world.collections.get(collection)?.find((r) => r.id === id && (!account || r.account === account))?.body;
  }

  async send(request: ProviderRequest): Promise<ProviderResponse> {
    request.signal?.throwIfAborted();
    const url = new URL(request.url);
    const matched = this.#match(request, url);
    const body = request.body === undefined ? new Uint8Array() : typeof request.body === 'string' ? encoder.encode(request.body) : request.body;
    this.#now += 5 + (this.#next() % 40);
    const faults = this.#faults(matched.id);
    const record = (status: number | null, bytes: number, corrupted = false): void => {
      this.calls.push({
        at: this.#now, operation: matched.id, status, requestBytes: body.length, responseBytes: bytes,
        unusable: corrupted || status === null || status === 429 || status >= 500,
        // A digest keeps the record comparable without keeping the token or the body.
        requestDigest: sha256(`${request.method} ${url.pathname}${url.search} ${createHash('sha256').update(body).digest('hex')}`),
      });
    };
    const silent = async (message: string): Promise<never> => { record(null, 0); throw new NoResponse(message); };
    if (faults.has('timeout')) {
      record(null, 0);
      return new Promise((_, reject) => {
        const stop = (): void => reject(new NoResponse('timed out'));
        if (request.signal) request.signal.addEventListener('abort', stop, { once: true });
        else stop();
      });
    }
    if (faults.has('connection_reset')) return silent('connection reset');
    if (faults.has('token_expired')) {
      const token = this.world.tokens.get(request.token);
      if (token) token.status = 'disabled';
    }
    let response: ProviderResponse;
    try {
      if (faults.has('server_error')) throw new ProviderError(503, 10013, 'Service unavailable');
      if (faults.has('rate_limited') || this.#overLimit(request.token)) throw new ProviderError(429, 971, 'Rate limited');
      response = matched.answer(url, body, faults);
      if (faults.has('lost_acknowledgement')) return await silent('connection closed before the response');
    } catch (error) {
      if (!(error instanceof ProviderError)) throw error;
      response = envelope(null, { status: error.status, errors: [{ code: error.code, message: error.message }] });
      if (error.status === 429) response = { ...response, headers: { ...response.headers, 'retry-after': '2' } };
    }
    const delivery = faults.has('body_interrupted') ? 'interrupted' : faults.has('body_stalled') ? 'stalled' : null;
    const corrupted = faults.has('malformed') || faults.has('wrong_type') || faults.has('missing_result') || delivery !== null;
    if (faults.has('malformed')) response = { ...response, body: response.body.slice(0, Math.max(1, response.body.length >> 1)) };
    if (faults.has('wrong_type')) response = { status: 200, headers: { 'content-type': 'text/html' }, body: encoder.encode('<html>challenge</html>') };
    if (faults.has('missing_result')) response = { ...response, body: encoder.encode('{"success":true,"errors":[],"messages":[]}') };
    if (delivery !== null) response = { ...response, delivery, body: response.body.slice(0, Math.floor(response.body.length / 2)) };
    const date = new Date(this.#now + (faults.has('clock_skew') ? 86_400_000 : 0)).toUTCString();
    record(response.status, response.body.length, corrupted);
    return { ...response, headers: { ...response.headers, date } };
  }

  #next(): number {
    // xorshift32: small, seeded and the same on every platform.
    let x = this.#random;
    x ^= x << 13; x ^= x >>> 17; x ^= x << 5;
    this.#random = x >>> 0;
    return this.#random;
  }

  #faults(operation: string): Set<FaultKind> {
    const active = new Set<FaultKind>();
    for (const fault of this.scenario.faults ?? []) {
      if (fault.operation !== '*' && fault.operation !== operation) continue;
      const count = (this.#seen.get(fault) ?? 0) + 1;
      this.#seen.set(fault, count);
      const from = fault.from ?? 1;
      if (count >= from && count < from + (fault.times ?? 1)) active.add(fault.kind);
    }
    return active;
  }

  #overLimit(_token: string): boolean {
    const limit = this.scenario.requestsPerFiveMinutes ?? 1200;
    return this.calls.filter((call) => call.at > this.#now - 300_000).length >= limit;
  }

  #refuse(detail: string): never {
    this.refusals.push(detail);
    throw new UnregisteredOperation(detail);
  }

  #match(request: ProviderRequest, url: URL): { id: string; answer: (url: URL, body: Uint8Array, faults: Set<FaultKind>) => ProviderResponse } {
    if (url.username || url.password || url.hash || url.protocol !== 'https:' || url.port) this.#refuse('url_form');
    const s3 = /^([a-f0-9]{32})\.r2\.cloudflarestorage\.com$/.exec(url.hostname);
    if (s3) {
      const bucket = /^\/([a-z0-9-]+)$/.exec(url.pathname);
      if (request.method !== 'GET' || !bucket || url.searchParams.get('list-type') !== '2') this.#refuse(`${request.method} s3`);
      return { id: 'protocol.s3_list', answer: (u) => this.#listObjects(request, s3[1]!, bucket![1]!, u) };
    }
    if (!request.url.startsWith(`${API}/`)) this.#refuse(`host ${url.hostname}`);
    const path = url.pathname.slice('/client/v4'.length);
    if (path === '/graphql' && request.method === 'POST') {
      return { id: 'protocol.graphql', answer: (_, body, faults) => this.#graphql(request, body, faults) };
    }
    if (/^\/accounts\/[^/]+\/billable\/usage$/.test(path) && (request.method === 'GET' || request.method === 'POST')) {
      // Restricted alpha: ordinary accounts do not have it.
      return { id: 'protocol.billable_usage', answer: () => { throw new ProviderError(403, 10000, 'Not entitled'); } };
    }
    const candidates = this.#routes.filter((route) => route.method === request.method && route.pattern.test(path));
    if (!candidates.length) this.#refuse(`${request.method} ${path}`);
    // The D1 query path is registered twice, as a read and as a write. The token decides which one applies.
    const held = this.world.tokens.get(request.token)?.permissions;
    const operation = candidates.find((route) => held?.has(route.permission ?? '')) ?? candidates[0]!;
    const parameters = operation.pattern.exec(path)!.groups ?? {};
    return { id: operation.id, answer: (u, body, faults) => this.#rest(operation, parameters, request, u, body, faults) };
  }

  #authorize(request: ProviderRequest, permission: string, account?: string, zone?: string): Token {
    const token = this.world.tokens.get(request.token);
    if (!token || token.status !== 'active' || (token.expiresAt !== null && token.expiresAt <= this.#now)) {
      throw new ProviderError(401, 1000, 'Invalid API Token');
    }
    if (permission !== 'self verify' && !token.permissions.has(permission)) throw new ProviderError(403, 10000, 'Authentication error');
    if ((account && !token.accounts.has(account)) || (zone && !token.zones.has(zone))) {
      throw new ProviderError(403, 9109, 'Unauthorized to access requested resource');
    }
    return token;
  }

  #rest(operation: Operation, parameters: Record<string, string>, request: ProviderRequest, url: URL, body: Uint8Array, faults: Set<FaultKind>): ProviderResponse {
    const { account_id: account, zone_id: zone, ...rest } = parameters;
    const token = this.#authorize(request, operation.permission ?? `unconfirmed:${operation.id}`, account, zone);
    if (operation.behaviour === 'verify') {
      if ((operation.collection === 'account') !== (token.kind === 'account')) throw new ProviderError(400, 1001, 'Wrong token kind');
      return envelope({ id: fakeId(request.token), status: token.status, expires_on: token.expiresAt === null ? null : new Date(token.expiresAt).toISOString() });
    }
    const allowed = new Set(operation.paging);
    for (const key of url.searchParams.keys()) {
      if (allowed.has(key)) continue;
      if (PUBLISHED.get(shape(operation.method, operation.path))?.has(key)) this.#refuse(`${operation.id}: the parameter ${key} exists but is not simulated`);
      throw new ProviderError(400, 7003, `Unknown query parameter ${key}`);
    }
    const required = this.scenario.drift?.requiredQuery?.[operation.id];
    if (required && !url.searchParams.has(required)) throw new ProviderError(400, 7004, `Missing query parameter ${required}`);

    const values = Object.values(rest);
    const parent = PARENTED.has(operation.collection) ? values[0] : undefined;
    if (parent !== undefined && !this.#parentExists(operation.collection, parent, account!)) throw new ProviderError(404, 10007, 'Parent not found');
    const all = this.world.collections.get(operation.collection) ?? [];
    const visible = all.filter((r) =>
      (account ? r.account === account : zone ? r.zone === zone : token.accounts.has(r.account) && (operation.collection !== 'zones' || token.zones.has(r.id)))
      && (parent === undefined || r.parent === parent));
    const id = operation.collection === 'accounts' ? account! : operation.collection === 'zones' || operation.collection === 'api_gateway' ? zone! : values.at(-1)!;
    const find = (): Resource => {
      const found = visible.find((r) => r.id === id);
      if (!found || this.#read(found) === null) throw new ProviderError(404, 10007, 'Not found');
      return found;
    };
    const json = (): JsonObject => parseObject(request, body);
    const place = { account: account ?? all.find((r) => r.zone === zone)?.account ?? '', ...(zone ? { zone } : {}), ...(parent === undefined ? {} : { parent }) };
    const effect = (target: string, complete = true): void => { this.effects.push({ at: this.#now, operation: operation.id, target, complete }); };

    switch (operation.behaviour) {
      case 'list': return this.#list(operation, visible, url, request, faults);
      case 'item': return envelope(this.#read(find()));
      case 'phase': {
        const found = visible.find((r) => this.#read(r)?.['phase'] === parameters['ruleset_phase']);
        if (!found) throw new ProviderError(404, 10007, 'Not found');
        return envelope(this.#read(found));
      }
      case 'source': {
        find();
        const source = this.world.sources.get(`${account}/${id}`) ?? '';
        const boundary = 'sim-boundary';
        return {
          status: 200, headers: { 'content-type': `multipart/form-data; boundary=${boundary}` },
          body: encoder.encode(`--${boundary}\r\ncontent-disposition: form-data; name="index.js"; filename="index.js"\r\ncontent-type: application/javascript+module\r\n\r\n${source}\r\n--${boundary}--\r\n`),
        };
      }
      case 'telemetry': {
        const input = json();
        const frame = input['timeframe'] as JsonObject | undefined;
        if (typeof frame?.['from'] !== 'number' || typeof frame['to'] !== 'number') throw new ProviderError(400, 7005, 'timeframe is required');
        const events = visible.map((r) => r.body).filter((e) => (e['timestamp'] as number) >= (frame['from'] as number) && (e['timestamp'] as number) < (frame['to'] as number));
        return envelope({ events: { events, count: events.length } });
      }
      case 'query': {
        find();
        const sql = json()['sql'];
        const statement = typeof sql === 'string' ? this.world.statements.get(sha256(sql)) : undefined;
        if (!statement) throw new ProviderError(400, 7500, 'Statement is not registered');
        if (statement.write !== isWrite(operation)) throw new ProviderError(403, 10000, 'Authentication error');
        if (statement.write) effect(`d1/${id}`);
        return envelope([{ success: true, results: statement.rows, meta: { rows_read: statement.rows.length, rows_written: statement.write ? 1 : 0 } }]);
      }
      case 'create': case 'upsert': {
        const input = json();
        for (const name of REQUIRED[operation.collection] ?? []) {
          if (typeof input[name] !== 'string') throw new ProviderError(400, 7006, `${name} is required`);
        }
        const label = (REQUIRED[operation.collection] ?? ['name'])[operation.collection === 'dns' ? 1 : 0]!;
        const same = visible.find((r) => r.body[label] === input[label]);
        if (same && operation.behaviour === 'create') throw new ProviderError(409, 10014, 'Already exists');
        const newId = same?.id ?? (operation.collection === 'r2' ? String(input['name']) : (operation.collection === 'd1' ? fakeUuid : fakeId)(`${this.scenario.seed}:new:${(this.#sequence += 1)}`));
        const created: JsonObject = { ...input, [ID_FIELD[operation.collection] ?? 'id']: newId };
        if (same) this.#write(same, created);
        else {
          const resource: Resource = { id: newId, ...place, body: created };
          resource.before = null; resource.writtenAt = this.#now;
          this.world.collections.set(operation.collection, [...all, resource]);
        }
        effect(`${operation.collection}/${newId}`);
        return envelope(created);
      }
      case 'replace': case 'merge': {
        const target = find();
        if (operation.id === 'storage_change.patch.r2') {
          // This one takes its only argument from a header and has no body.
          const storage = header(request, 'cf-r2-storage-class');
          if (storage !== 'Standard' && storage !== 'InfrequentAccess') throw new ProviderError(400, 10062, 'cf-r2-storage-class is required');
          this.#write(target, { ...target.body, storage_class: storage });
          effect(`${operation.collection}/${id}`);
          return envelope(target.body);
        }
        const input = operation.collection === 'script_settings' ? parsePart(request, body, 'settings') : json();
        const keys = Object.keys(input);
        const identity = { [ID_FIELD[operation.collection] ?? 'id']: target.body[ID_FIELD[operation.collection] ?? 'id'] ?? target.id };
        if (flag(url, 'dry_run')) return envelope(null);
        if (faults.has('partial_apply')) {
          const half = Object.fromEntries(keys.slice(0, Math.ceil(keys.length / 2)).map((key) => [key, input[key]!]));
          this.#write(target, { ...target.body, ...half });
          effect(`${operation.collection}/${id}`, false);
          throw new ProviderError(500, 10002, 'Internal error');
        }
        const version: JsonObject = typeof target.body['version'] === 'string' && /^\d+$/.test(target.body['version']) ? { version: String(Number(target.body['version']) + 1) } : {};
        this.#write(target, operation.behaviour === 'merge' ? { ...target.body, ...input, ...identity } : { ...input, ...identity, ...version });
        effect(`${operation.collection}/${id}`);
        return envelope(target.body);
      }
      case 'delete': {
        find();
        this.world.collections.set(operation.collection, all.filter((r) => !(visible.includes(r) && r.id === id)));
        effect(`${operation.collection}/${id}`);
        return envelope({ id });
      }
      case 'secret': {
        const script = values[0]!;
        if (!this.#parentExists('versions', script, account!)) throw new ProviderError(404, 10007, 'Not found');
        const input = json();
        if (typeof input['name'] !== 'string' || typeof input['text'] !== 'string') throw new ProviderError(400, 7006, 'name and text are required');
        const secret = { type: 'secret_text', name: input['name'] }; // the value is not kept anywhere
        // As documented, a new secret is a new version that serves all traffic at once.
        const versions = this.#versions(account!, script);
        const bindings = this.#bindings(account!, script, versions[0]).filter((b) => b['name'] !== input['name']);
        const version = this.#upload(account!, script, versions, [...bindings, secret], { 'workers/triggered_by': 'secret' });
        this.#deploy(account!, script, [{ version_id: version.id, percentage: 100 }]);
        this.#secrets.push({ account: account!, script, name: input['name'], number: Number(version.body['number']) });
        effect(`secrets/${script}/${input['name']}`);
        return envelope(secret);
      }
      case 'upload': {
        const metadata = parsePart(request, body, 'metadata');
        const inherit = url.searchParams.get('bindings_inherit');
        if (inherit !== null && inherit !== 'strict') throw new ProviderError(400, 10057, 'bindings_inherit has only the value strict');
        const versions = this.#versions(account!, parent!);
        const latest = this.#bindings(account!, parent!, versions[0]);
        const asked = Array.isArray(metadata['bindings']) ? (metadata['bindings'] as JsonObject[]) : [];
        const bindings: JsonObject[] = [];
        const lost: string[] = [];
        for (const binding of asked) {
          if (binding['type'] !== 'inherit') { bindings.push(withoutValue(binding)); continue; }
          if (binding['version_id'] !== undefined && binding['version_id'] !== 'latest') throw new ProviderError(400, 10057, `inherit binding '${binding['name']}' is invalid: only the latest upload can be named here`);
          // The newest upload counts, also when another version serves the traffic.
          const found = latest.find((b) => b['name'] === (binding['old_name'] ?? binding['name']));
          if (found) bindings.push({ ...found, name: binding['name']! });
          else lost.push(String(binding['name']));
        }
        if (lost.length && inherit) throw new ProviderError(400, 10057, `inherit binding '${lost[0]}' is invalid`);
        const kept = Array.isArray(metadata['keep_bindings']) ? (metadata['keep_bindings'] as Json[]) : [];
        bindings.push(...latest.filter((b) => kept.includes(b['type']!) && !bindings.some((own) => own['name'] === b['name'])));
        const uploaded = this.#upload(account!, parent!, versions, bindings, { 'workers/tag': sha256(body), 'gefi/data-schema': '2' });
        effect(`versions/${uploaded.id}`);
        return envelope(uploaded.body);
      }
      case 'deploy': {
        const input = json();
        const parts = Array.isArray(input['versions']) ? (input['versions'] as JsonObject[]) : [];
        const versions = this.#versions(account!, parent!).slice(0, DEPLOYABLE);
        const chosen = parts.map((part) => versions.find((v) => v.id === part['version_id']));
        const shares = parts.map((part) => part['percentage']);
        if (input['strategy'] !== 'percentage' || !parts.length || parts.length > SPLIT || new Set(chosen).size !== parts.length || chosen.includes(undefined)
          || shares.some((share) => typeof share !== 'number' || !(share >= 0 && share <= 100)) || (shares as number[]).reduce((sum, share) => sum + share, 0) !== 100) {
          throw new ProviderError(400, 10033, 'One or two deployable versions must add up to 100 percent');
        }
        const changed = this.#secrets.filter((s) => s.account === account && s.script === parent && chosen.some((v) => Number(v!.body['number']) < s.number)).map((s) => s.name);
        if (changed.length && !flag(url, 'force')) {
          throw new ProviderError(400, 10220, `The following secrets have changed: ${[...new Set(changed)].join(', ')}`);
        }
        const deployment = this.#deploy(account!, parent!, parts);
        effect(`deployments/${deployment.id}`);
        return envelope(deployment.body);
      }
    }
  }

  /** The uploads of one Worker, newest first. */
  #versions(account: string, script: string): Resource[] {
    return (this.world.collections.get('versions') ?? []).filter((r) => r.account === account && r.parent === script).sort((a, b) => Number(b.body['number']) - Number(a.body['number']));
  }

  /** What an upload was bound to. The versions that the world starts with have the bindings of the settings. */
  #bindings(account: string, script: string, version: Resource | undefined): JsonObject[] {
    const settings = this.world.collections.get('script_settings')?.find((r) => r.account === account && r.id === script);
    const list = (version?.body['resources'] as JsonObject | undefined)?.['bindings'] ?? settings?.body['bindings'];
    return Array.isArray(list) ? (list as JsonObject[]).map(withoutValue) : [];
  }

  #upload(account: string, script: string, versions: readonly Resource[], bindings: readonly JsonObject[], annotations: JsonObject): Resource {
    const id = fakeUuid(`${this.scenario.seed}:new:${(this.#sequence += 1)}`);
    return this.#add('versions', account, script, {
      id, number: Number(versions[0]?.body['number'] ?? 0) + 1, metadata: { created_on: new Date(this.#now).toISOString() }, annotations, resources: { bindings },
    });
  }

  #deploy(account: string, script: string, versions: readonly JsonObject[]): Resource {
    const id = fakeUuid(`${this.scenario.seed}:new:${(this.#sequence += 1)}`);
    return this.#add('deployments', account, script, { id, strategy: 'percentage', created_on: new Date(this.#now).toISOString(), versions });
  }

  #add(collection: 'versions' | 'deployments', account: string, parent: string, body: JsonObject): Resource {
    const resource: Resource = { id: String(body['id']), account, parent, body, before: null, writtenAt: this.#now };
    this.world.collections.set(collection, [...(this.world.collections.get(collection) ?? []), resource]);
    return resource;
  }

  #parentExists(collection: string, parent: string, account: string): boolean {
    const owner = { versions: 'scripts', deployments: 'scripts', builds: 'scripts', pages_deployments: 'pages', kv_keys: 'kv', consumers: 'queues' }[collection]!;
    return (this.world.collections.get(owner) ?? []).some((r) => (collection === 'builds' ? r.body['tag'] : r.id) === parent && r.account === account);
  }

  /** A write is visible at once in the truth, and to readers only after the replica lag. */
  #read(resource: Resource): JsonObject | null {
    const lag = this.scenario.replicaLagMs ?? 0;
    return resource.writtenAt !== undefined && this.#now < resource.writtenAt + lag ? (resource.before ?? null) : resource.body;
  }

  #write(resource: Resource, body: JsonObject): void {
    resource.before = resource.body; resource.writtenAt = this.#now; resource.body = body;
  }

  #list(operation: Operation, visible: readonly Resource[], url: URL, request: ProviderRequest, faults: Set<FaultKind>): ProviderResponse {
    const query = url.searchParams;
    const owner = query.get('account.id');
    const after = query.get('start_after');
    let items = visible.filter((r) => owner === null || r.account === owner).map((r) => this.#read(r)).filter((body) => body !== null);
    // The provider puts the newest first, so the first deployment is the active one.
    if (operation.collection === 'versions' || operation.collection === 'deployments') items.reverse();
    if (after !== null) items = items.filter((item) => String(item['name']) > after);
    const since = query.get('since');
    const until = query.get('before') ?? query.get('until');
    const time = (item: JsonObject): string => String((item['action'] as JsonObject | undefined)?.['time'] ?? item['created_on'] ?? '');
    if (since) items = items.filter((item) => time(item) >= since);
    if (until) items = items.filter((item) => time(item) < until);
    const sizeKey = operation.paging.includes('per_page') ? 'per_page' : operation.paging.includes('limit') ? 'limit' : null;
    const wrap = (page: readonly JsonObject[]): Json => (operation.wrap ? { [operation.wrap]: page } : page);
    if (!sizeKey) return envelope(wrap(items));
    const size = bounded(query.get(sizeKey), sizeKey === 'limit' ? 1000 : 100, sizeKey === 'limit' ? 1000 : 20);
    const cursorKey = operation.paging.includes('cursor') ? 'cursor' : operation.paging.includes('page_token') ? 'page_token' : null;
    const page = query.get('page');
    if (page !== null || !cursorKey) {
      const number = bounded(page, 100_000, 1);
      const slice = items.slice((number - 1) * size, number * size);
      return envelope(wrap(slice), { info: { page: number, per_page: size, count: slice.length, total_count: items.length, total_pages: Math.ceil(items.length / size) } });
    }
    // Cursors are bound to the operation and the token, so a copied or edited one is refused.
    const seal = (offset: number): string => `${offset}.${sha256(`${operation.id}:${url.pathname}:${request.token}:${offset}`).slice(0, 16)}`;
    const cursor = query.get(cursorKey);
    const offset = cursor === null || cursor === '' ? 0 : Number(cursor.split('.')[0]);
    if (cursor && seal(offset) !== cursor) throw new ProviderError(400, 10001, 'Invalid cursor');
    const slice = items.slice(offset, offset + size);
    const next = faults.has('cursor_loop') ? seal(offset) : offset + size < items.length ? seal(offset + size) : '';
    return envelope(wrap(slice), { info: { count: slice.length, per_page: size, cursor: next } });
  }

  #graphql(request: ProviderRequest, body: Uint8Array, faults: Set<FaultKind>): ProviderResponse {
    const input = parseObject(request, body);
    const variables = (input['variables'] ?? {}) as JsonObject;
    const document = typeof input['query'] === 'string' ? this.world.graphql.get(sha256(input['query'])) : undefined;
    if (!document) this.#refuse('graphql document');
    const tag = variables['account'] ?? variables['tag'];
    if (typeof tag !== 'string') throw new ProviderError(400, 7006, 'an account or zone tag is required');
    this.#authorize(request, 'Account Analytics Read', ...(document!.scope === 'account' ? [tag] : [undefined, tag]));
    const errors = faults.has('graphql_partial') ? [{ message: `quota exceeded for dataset. ${INJECTION}`, path: ['viewer', 'accounts', 0] }] : null;
    // GraphQL answers 200 without the REST envelope, even when it failed.
    return { status: 200, headers: { 'content-type': 'application/json' }, body: encoder.encode(JSON.stringify({ data: document!.resolve(variables), errors })) };
  }

  #listObjects(request: ProviderRequest, account: string, bucket: string, url: URL): ProviderResponse {
    this.#authorize(request, 'Object Read only', account);
    const objects = this.world.objects.get(`${account}/${bucket}`);
    const xml = (status: number, text: string): ProviderResponse => ({ status, headers: { 'content-type': 'application/xml' }, body: encoder.encode(`<?xml version="1.0" encoding="UTF-8"?>${text}`) });
    if (!objects) return xml(404, '<Error><Code>NoSuchBucket</Code></Error>');
    const prefix = url.searchParams.get('prefix') ?? '';
    const size = bounded(url.searchParams.get('max-keys'), 1000, 1000);
    const matching = objects.filter((object) => object.key.startsWith(prefix));
    const offset = Number(url.searchParams.get('continuation-token') ?? '0');
    if (!Number.isInteger(offset) || offset < 0) return xml(400, '<Error><Code>InvalidArgument</Code></Error>');
    const slice = matching.slice(offset, offset + size);
    const more = offset + size < matching.length;
    return xml(200, `<ListBucketResult><Name>${bucket}</Name><Prefix>${prefix}</Prefix><KeyCount>${slice.length}</KeyCount><IsTruncated>${more}</IsTruncated>${more ? `<NextContinuationToken>${offset + size}</NextContinuationToken>` : ''}${slice.map((o) => `<Contents><Key>${o.key}</Key><Size>${o.size}</Size><ETag>${o.etag}</ETag><LastModified>2025-12-31T00:00:00.000Z</LastModified></Contents>`).join('')}</ListBucketResult>`);
  }
}

function envelope(result: Json, options: { status?: number; errors?: readonly JsonObject[]; info?: JsonObject } = {}): ProviderResponse {
  const body = { success: !options.errors, errors: options.errors ?? [], messages: [], result, ...(options.info ? { result_info: options.info } : {}) };
  return { status: options.status ?? 200, headers: { 'content-type': 'application/json' }, body: encoder.encode(JSON.stringify(body)) };
}

function header(request: ProviderRequest, name: string): string {
  return Object.entries(request.headers ?? {}).find(([key]) => key.toLowerCase() === name)?.[1] ?? '';
}

function parseObject(request: ProviderRequest, body: Uint8Array): JsonObject {
  if (!header(request, 'content-type').startsWith('application/json')) throw new ProviderError(415, 6003, 'Expected application/json');
  try {
    const value: unknown = JSON.parse(decoder.decode(body));
    if (value !== null && typeof value === 'object' && !Array.isArray(value)) return value as JsonObject;
  } catch { /* fall through */ }
  throw new ProviderError(400, 6007, 'Malformed JSON');
}

/** Worker uploads and settings are multipart forms in which one named part holds a JSON object. */
const withoutValue = ({ text: _, ...binding }: JsonObject): JsonObject => binding;
function flag(url: URL, name: string): boolean {
  const value = url.searchParams.get(name);
  if (value !== null && value !== 'true' && value !== 'false') throw new ProviderError(400, 7003, `${name} must be true or false`);
  return value === 'true';
}

function parsePart(request: ProviderRequest, body: Uint8Array, name: string): JsonObject {
  const boundary = /^multipart\/form-data; boundary=(\S+)$/.exec(header(request, 'content-type'))?.[1];
  if (!boundary) throw new ProviderError(400, 10021, 'Expected multipart/form-data');
  const part = decoder.decode(body).split(`--${boundary}`).map((text) => /^\r\n([\s\S]*?)\r\n\r\n([\s\S]*)\r\n$/.exec(text))
    .find((match) => match?.[1]!.toLowerCase().includes(`; name="${name}"`));
  try {
    const value: unknown = JSON.parse(part?.[2] ?? '');
    if (value !== null && typeof value === 'object' && !Array.isArray(value)) return value as JsonObject;
  } catch { /* fall through */ }
  throw new ProviderError(400, 10021, `The ${name} part must be a JSON object`);
}

function bounded(text: string | null, maximum: number, fallback: number): number {
  if (text === null) return fallback;
  const value = Number(text);
  if (!/^\d+$/.test(text) || value < 1 || value > maximum) throw new ProviderError(400, 7001, 'Invalid page size or number');
  return value;
}
