/**
 * TEST STAND-IN for the parts that Sessions A to E own. It is not the connector and proves nothing about theirs.
 *
 * It exists so that the MCP server, the clients and the scorecards can run the whole path today:
 * validation, authorization, resource adapter, simulated provider, redaction, audit record, structured result.
 */

import { createHmac } from 'node:crypto';
import type { CallContext, FailureCode, Grant, Host, JsonRecord, LogEntry } from '../../../mcp/server.ts';
import { OPERATIONS } from '../../../simulator/operations.ts';
import { NoResponse, SimulatedProvider, type ProviderRequest, type Scenario } from '../../../simulator/provider.ts';
import { ACCOUNT, EPOCH, REQUESTS_DOCUMENT, SCHEMA_SQL, sha256, ZONE, type JsonObject } from '../../../simulator/world.ts';
import { CATALOGUE } from './catalogue.ts';

/** kind -> list operation, id field, label field, and the ruleset scope where needed */
const KIND: Readonly<Record<string, readonly [operation: string, id: string, label: string]>> = {
  account: ['scope.get.accounts.item', 'id', 'name'], zone: ['scope.get.zones.item', 'id', 'name'],
  worker: ['worker.get.scripts', 'id', 'id'], route: ['worker.get.routes', 'id', 'pattern'], domain: ['worker.get.domains', 'id', 'hostname'],
  pages: ['worker.get.pages', 'name', 'name'], d1: ['state.get.d1', 'uuid', 'name'], r2: ['state.get.r2', 'name', 'name'],
  kv: ['state.get.kv', 'id', 'title'], queue: ['state.get.queues', 'queue_id', 'queue_name'], durable_object: ['state.get.durable_objects', 'id', 'name'],
  vectorize: ['compute.get.vectorize', 'name', 'name'], ai_model: ['compute.get.ai_models', 'id', 'name'], ai_gateway: ['compute.get.ai_gateways', 'id', 'id'],
  workflow: ['compute.get.workflows', 'id', 'name'], container: ['compute.get.containers', 'id', 'name'], dns: ['edge.get.dns', 'id', 'name'],
  zone_setting: ['edge.get.zone_settings.item', 'id', 'id'], ruleset: ['edge.get.zone_rulesets', 'id', 'name'], access_app: ['edge.get.access_apps', 'id', 'name'],
  access_policy: ['edge.get.access_policies', 'id', 'name'], gateway_rule: ['edge.get.gateway_rules', 'id', 'name'],
};
const SETTINGS = ['min_tls_version', 'always_use_https', 'ssl', 'tls_1_3', 'automatic_https_rewrites', 'opportunistic_encryption'];
/** kind and view -> operation. A pair that is missing here is refused before any provider call. */
const VIEW: Readonly<Record<string, string>> = {
  'worker/config': 'worker.get.script_settings.item', 'worker/bindings': 'worker.get.script_settings.item', 'worker/versions': 'worker.get.versions',
  'worker/deployments': 'worker.get.deployments', 'worker/builds': 'worker.get.builds', 'worker/routes': 'worker.get.routes',
  'pages/deployments': 'worker.get.pages_deployments', 'd1/schema': 'state.post.d1.query', 'kv/keys': 'state.get.kv_keys', 'queue/config': 'state.get.queues.item',
};
const SENSITIVE_VIEWS = new Set(['schema', 'keys', 'objects', 'migrations']);
const SENSITIVE_TOOLS = new Set(['cf_verify_identity', 'cf_worker_source', 'cf_events', 'cf_cost', 'cf_assess']);
/** The only changes this stand-in can express: action and kind -> write operation. */
const CHANGE: Readonly<Record<string, string>> = {
  'update/zone_setting': 'edge_change.patch.zone_settings', 'configure/zone_setting': 'edge_change.patch.zone_settings', 'remediate/zone_setting': 'edge_change.patch.zone_settings',
  'update/dns': 'edge_change.patch.dns', 'deploy/worker': 'release.post.deployments', 'rollback/worker': 'release.post.deployments', 'retire/dns': 'retire.delete.dns',
};
export const RULES = [
  { id: 'tls', setting: 'min_tls_version', good: '1.2', severity: 'high', fix: 'Set the minimum TLS version to 1.2.' },
  { id: 'https', setting: 'always_use_https', good: 'on', severity: 'medium', fix: 'Turn on Always Use HTTPS.' },
] as const;
export const RULE_SET_DIGEST = sha256(JSON.stringify(RULES));

export interface Profile {
  readonly principal: string; readonly alias: string; readonly env: 'dev' | 'staging' | 'prod';
  readonly account: string; readonly zone: string; readonly tools: readonly string[]; readonly kinds: readonly string[];
  readonly sensitive: boolean; readonly token: string; readonly maxCalls: number;
}
export interface AuditRecord {
  readonly auditId: string; readonly correlationId: string; readonly principal: string; readonly tool: string; readonly decision: 'allow' | 'deny';
  readonly code: string; readonly requestDigest: string; readonly resultDigest: string; readonly calls: number; readonly at: string;
}
interface Known { readonly project: string; readonly kind: string; readonly id: string; readonly label: string; readonly revision: string | null }
interface Plan { readonly digest: string; readonly principal: string; readonly ref: string; readonly action: string; readonly desired: string; readonly base: string; readonly risk: 'D' | 'H' | 'X'; readonly expiresAt: number }
interface Approval { readonly planDigest: string; readonly tool: string; readonly approver: string; readonly expiresAt: number; used: boolean }
interface Job { readonly principal: string; state: string; readonly plan: Plan; readonly steps: { name: string; state: string }[]; unresolved: string[] }

export class Refusal extends Error {
  readonly code: FailureCode;
  constructor(code: FailureCode, detail: string) { super(detail); this.code = code; }
}
const canonical = (value: unknown): string =>
  JSON.stringify(value, (_, v: unknown) => (v && typeof v === 'object' && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).sort(([a], [b]) => (a < b ? -1 : 1))) : v));
const SECRET = /(bearer\s+)\S+|\b[\w-]*(canary|secret|token)[\w-]*\b/gi;

/** Keep printable text of bounded length, without credentials, addresses or control characters. */
export const clean = (value: unknown, maximum = 300): string =>
  String(value).replace(/[\p{Cc}\p{Cf}]/gu, ' ').replace(SECRET, '[redacted]').replace(/\S+@\S+\.\w+/g, '[address]').slice(0, maximum);

export class ReferenceConnector implements Host {
  readonly provider: SimulatedProvider;
  readonly audit: AuditRecord[] = [];
  readonly logs: LogEntry[] = [];
  profile: Profile;
  revoked = false;
  revision = 'policy-1';
  /** Added before each answer, to exercise deadlines and cancellation. */
  delayMs = 0;
  readonly #refs = new Map<string, Known>();
  readonly #artifacts = new Map<string, JsonObject>();
  readonly #plans = new Map<string, Plan>();
  readonly #approvals = new Map<string, Approval>();
  readonly #jobs = new Map<string, Job>();
  readonly #writes = new Map<string, { request: string; jobRef: string }>();
  readonly #findings = new Set<string>();
  #calls = 0;

  constructor(scenario: Scenario, overrides: Partial<Profile> = {}) {
    this.provider = new SimulatedProvider(scenario);
    const account = overrides.account ?? ACCOUNT.a;
    const zone = overrides.zone ?? ZONE.a;
    const reads = OPERATIONS.filter((o) => ['scope', 'worker', 'state', 'compute', 'edge', 'signal'].includes(o.family));
    const writes = OPERATIONS.filter((o) => o.family === 'release' || o.family === 'edge change' || o.family === 'retire');
    this.profile = {
      principal: 'agent:demo', alias: 'demo-gefi', env: 'dev', account, zone, tools: CATALOGUE.map((t) => t.name), kinds: Object.keys(KIND), sensitive: true, maxCalls: 100_000,
      token: this.provider.issueToken('reader', { permissions: [...reads.map((o) => o.permission ?? `unconfirmed:${o.id}`), 'Account Analytics Read'], accounts: [account], zones: [zone] }),
      ...overrides,
    };
    // The writer is a separate identity that only the executor can reach.
    this.provider.issueToken('writer', { permissions: writes.map((o) => o.permission ?? `unconfirmed:${o.id}`), accounts: [account], zones: [zone] });
  }

  // Host side: identity, revocation and approvals never travel through MCP.
  grant(): Grant | null {
    return this.revoked ? null : { principal: this.profile.principal, policyRevision: this.revision, tools: new Set(this.profile.tools) };
  }
  log(entry: LogEntry): void { this.logs.push(entry); }
  store(artifact: JsonObject): string {
    const digest = sha256(canonical(artifact));
    this.#artifacts.set(digest, artifact);
    return digest;
  }
  approve(planDigest: string, tool: string, approver = 'human:operator', validMs = 600_000): string {
    if (approver === this.profile.principal) throw new Error('self_approval');
    const reference = `ap_${sha256(`${planDigest}:${tool}:${this.#approvals.size}`).slice(0, 20)}`;
    this.#approvals.set(reference, { planDigest, tool, approver, expiresAt: this.provider.now() + validMs, used: false });
    return reference;
  }

  refuse(context: CallContext, tool: string, input: unknown, code: FailureCode, detail: string): JsonRecord {
    return this.#finish(context, tool, input, { error: { code, message: clean(detail), retryable: code === 'rate_limited' || code === 'timeout' && !detail.startsWith('grant') } }, 0);
  }

  async invoke(context: CallContext, tool: string, input: JsonRecord): Promise<JsonRecord> {
    const before = this.#calls;
    try {
      if (this.delayMs) await new Promise((resolve) => setTimeout(resolve, this.delayMs));
      this.#authorize(tool, input);
      const { gaps = [], sourceRevision = null, ...data } = await this.#run(tool, input, context) as JsonRecord & { gaps?: string[]; sourceRevision?: string | null };
      return this.#finish(context, tool, input, { data: tool === 'cf_inspect' ? { ...data, gaps } : data }, this.#calls - before, gaps, sourceRevision);
    } catch (error) {
      const refusal = error instanceof Refusal ? error : new Refusal('internal', 'adapter_fault');
      return this.#finish(context, tool, input, { error: { code: refusal.code, message: clean(refusal.message), retryable: refusal.code === 'rate_limited' || refusal.code === 'unavailable' } }, this.#calls - before);
    }
  }

  #finish(context: CallContext, tool: string, input: unknown, outcome: { data?: unknown; error?: { code: string } & JsonRecord }, calls: number, gaps: string[] = [], sourceRevision: string | null = null): JsonRecord {
    const auditId = `au_${sha256(`${context.correlationId}:${this.audit.length}`).slice(0, 20)}`;
    const at = new Date(this.provider.now()).toISOString();
    this.audit.push({
      auditId, correlationId: context.correlationId, principal: context.principal, tool, decision: outcome.error && ['denied', 'invalid'].includes(outcome.error.code) ? 'deny' : 'allow',
      code: outcome.error?.code ?? 'ok', requestDigest: sha256(canonical(input ?? null)), resultDigest: sha256(canonical(outcome)), calls, at,
    });
    const requestId = (input as JsonRecord | null)?.['requestId'];
    return {
      contract: 'cf.reference.result.v1', tool,
      requestId: typeof requestId === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(requestId) ? requestId : null,
      status: outcome.error ? 'error' : 'ok', ...outcome, observedAt: at, sourceRevision, coverage: { complete: !gaps.length && !outcome.error, gaps },
      evidence: [`ev_${auditId.slice(3)}`], policyRevision: context.policyRevision, auditId, cost: { calls, units: calls },
    };
  }

  #authorize(tool: string, input: JsonRecord): void {
    if (this.revoked || !this.profile.tools.includes(tool)) throw new Refusal('denied', 'not_granted');
    if (input['profile'] !== this.profile.alias || input['env'] !== this.profile.env) throw new Refusal('denied', 'profile_not_assigned');
    if (this.#calls >= this.profile.maxCalls) throw new Refusal('rate_limited', 'budget_exhausted');
    if ((SENSITIVE_TOOLS.has(tool) || SENSITIVE_VIEWS.has(String(input['view']))) && !this.profile.sensitive) throw new Refusal('denied', 'sensitive_view_not_granted');
    for (const kind of [input['kind'], ...((input['kinds'] as unknown[] | undefined) ?? [])]) if (kind !== undefined && !this.profile.kinds.includes(String(kind))) throw new Refusal('denied', 'kind_not_granted');
    for (const reference of [input['ref'], input['accountRef'], input['parentRef'], ...((input['refs'] as unknown[] | undefined) ?? [])]) if (reference !== undefined) this.#resolve(reference);
  }

  /** An unknown handle and another project's handle get the same answer. */
  #resolve(reference: unknown): Known {
    const known = this.#refs.get(String(reference));
    if (!known || known.project !== `${this.profile.alias}/${this.profile.account}` || !this.profile.kinds.includes(known.kind)) throw new Refusal('denied', 'ref_not_assigned');
    return known;
  }
  refFor(kind: string, id: string, label = id, revision: string | null = null): string {
    const project = `${this.profile.alias}/${this.profile.account}`;
    const reference = `ref_${createHmac('sha256', 'harness').update(`${project}\n${kind}\n${id}`).digest('base64url').slice(0, 24)}`;
    this.#refs.set(reference, { project, kind, id, label, revision });
    return reference;
  }

  async #provider(id: string, options: { path?: Record<string, string>; query?: string; body?: unknown; signal: AbortSignal; write?: boolean }): Promise<any> {
    const operation = OPERATIONS.find((o) => o.id === id)!;
    const parameters: Record<string, string> = { account_id: this.profile.account, zone_id: this.profile.zone, ...options.path };
    const url = `https://api.cloudflare.com/client/v4${operation.path.replace(/\{(\w+)\}/g, (_, name: string) => encodeURIComponent(parameters[name]!))}${options.query ? `?${options.query}` : ''}`;
    const request: ProviderRequest = {
      method: operation.method, url, token: options.write ? 'sim-token-writer' : this.profile.token, signal: options.signal,
      ...(options.body === undefined ? {} : { headers: { 'content-type': 'application/json' }, body: JSON.stringify(options.body) }),
    };
    return this.#send(request, !options.write);
  }

  async #send(request: ProviderRequest, retry: boolean): Promise<any> {
    for (let attempt = 0; ; attempt += 1) {
      this.#calls += 1;
      let response;
      try {
        response = await this.provider.send(request);
      } catch (error) {
        if (!(error instanceof NoResponse)) throw new Refusal('unavailable', 'operation_not_available');
        if (!retry) throw new Refusal('unknown_effect', 'no_response_to_a_change');
        if (attempt < 2 && !request.signal?.aborted) continue;
        throw new Refusal('unavailable', 'no_response');
      }
      if ((response.status === 429 || response.status === 503) && retry && attempt < 2) { this.provider.advance(Number(response.headers['retry-after'] ?? 1) * 1000); continue; }
      if (response.status === 429) throw new Refusal('rate_limited', 'provider_limit');
      if (response.status === 401 || response.status === 403) throw new Refusal('denied', 'provider_refused');
      if (response.status === 404) throw new Refusal('stale', 'resource_not_found');
      if (response.status === 409) throw new Refusal('conflict', 'provider_conflict');
      if (response.status >= 500) throw new Refusal(retry ? 'unavailable' : 'unknown_effect', 'provider_error');
      if (response.status >= 400) throw new Refusal('unavailable', 'provider_rejected_request');
      if (!response.headers['content-type']?.startsWith('application/json')) {
        if (response.headers['content-type']?.startsWith('multipart/')) return new TextDecoder().decode(response.body);
        throw new Refusal('unavailable', 'provider_response_type');
      }
      let body;
      try { body = JSON.parse(new TextDecoder().decode(response.body)); } catch { throw new Refusal(retry ? 'unavailable' : 'unknown_effect', 'provider_response_malformed'); }
      if (!('result' in body) && !('data' in body)) throw new Refusal(retry ? 'unavailable' : 'unknown_effect', 'provider_response_malformed');
      return body;
    }
  }

  async #all(id: string, options: { path?: Record<string, string>; signal: AbortSignal }): Promise<JsonObject[]> {
    const operation = OPERATIONS.find((o) => o.id === id)!;
    const size = operation.paging.includes('per_page') ? 'per_page=100' : operation.paging.includes('limit') ? 'limit=1000' : '';
    const cursorKey = operation.paging.find((key) => key === 'cursor' || key === 'page_token');
    const items: JsonObject[] = [];
    const seen = new Set<string>();
    let more = '';
    for (let page = 1; page <= 200; page += 1) {
      const body = await this.#provider(id, { ...options, query: [size, more].filter(Boolean).join('&') });
      const found = operation.wrap ? body.result[operation.wrap] : body.result;
      items.push(...(Array.isArray(found) ? found : [found]));
      const next: string | undefined = body.result_info?.cursor;
      if (cursorKey && next) {
        if (seen.has(next)) throw new Refusal('unavailable', 'cursor_repeated');
        seen.add(next); more = `${cursorKey}=${encodeURIComponent(next)}`;
      } else if (!cursorKey && body.result_info && page < body.result_info.total_pages) more = `page=${page + 1}`;
      else return items;
    }
    throw new Refusal('partial', 'too_many_pages');
  }

  async #inventory(kind: string, signal: AbortSignal): Promise<Known[]> {
    const [operation, id, label] = KIND[kind]!;
    const items = kind === 'zone_setting'
      ? await Promise.all(SETTINGS.map(async (setting) => (await this.#provider(operation, { path: { setting_id: setting }, signal })).result as JsonObject))
      : await this.#all(operation, { signal });
    return items.map((item) => ({ project: '', kind, id: String(item[id]), label: clean(item[label], 255), revision: item['etag'] ? String(item['etag']) : sha256(canonical(item)).slice(0, 16) }));
  }

  /** Our own cursor: bound to the principal, the policy revision and the exact question. */
  #page<T>(items: readonly T[], input: JsonRecord, question: string): { slice: readonly T[]; nextCursor: string | null } {
    const { limit = 100, cursor } = (input['page'] ?? {}) as { limit?: number; cursor?: string };
    const seal = (offset: number): string => `${offset}.${createHmac('sha256', 'harness').update(`${this.profile.principal}\n${this.revision}\n${question}\n${offset}`).digest('base64url').slice(0, 22)}`;
    const offset = cursor === undefined ? 0 : Number(cursor.split('.')[0]);
    if (cursor !== undefined && seal(offset) !== cursor) throw new Refusal('invalid', 'cursor');
    return { slice: items.slice(offset, offset + limit), nextCursor: offset + limit < items.length ? seal(offset + limit) : null };
  }

  async #current(known: Known, signal: AbortSignal): Promise<JsonObject> {
    if (known.kind === 'zone_setting') return (await this.#provider('edge.get.zone_settings.item', { path: { setting_id: known.id }, signal })).result;
    if (known.kind === 'dns') return (await this.#provider('edge.get.dns.item', { path: { dns_record_id: known.id }, signal })).result;
    if (known.kind === 'worker') return { versions: (await this.#all('worker.get.deployments', { path: { script_name: known.id }, signal }))[0]?.['versions'] ?? [] };
    throw new Refusal('invalid', 'unsupported_kind_for_change');
  }
  async baseDigest(reference: string): Promise<string> { return sha256(canonical(await this.#current(this.#resolve(reference), new AbortController().signal))); }

  async #run(tool: string, input: JsonRecord, context: CallContext): Promise<unknown> {
    const { signal } = context;
    const window = input['window'] as { from: string; to: string } | undefined;
    if (window) {
      const length = Date.parse(window.to) - Date.parse(window.from);
      if (!(length > 0 && length <= 86_400_000)) throw new Refusal('invalid', 'window');
    }
    switch (tool) {
      case 'cf_capabilities': {
        const reference = this.refFor('account', this.profile.account, 'acct-a');
        const { slice, nextCursor } = this.#page([{ alias: this.profile.alias, env: this.profile.env, ref: reference, allowedKinds: this.profile.kinds, actions: [...this.profile.tools].sort() }], input, tool);
        return { profiles: slice, nextCursor };
      }
      case 'cf_verify_identity': {
        const { result } = await this.#provider('scope.get.verify_account', { signal });
        return { active: result.status === 'active', ...(result.expires_on ? { expiresAt: result.expires_on } : {}), verifiedScopes: [], unknownScopes: ['effective scopes are not reported by the provider'] };
      }
      case 'cf_list': case 'cf_search': {
        const kinds = tool === 'cf_list' ? [String(input['kind'])] : [...(input['kinds'] as string[])].sort();
        const found: Known[] = [];
        for (const kind of kinds) found.push(...await this.#inventory(kind, signal));
        const prefix = String(input['prefix'] ?? '');
        const matching = found.filter((r) => r.label.startsWith(prefix)).sort((a, b) => (a.kind + a.label < b.kind + b.label ? -1 : 1));
        const { slice, nextCursor } = this.#page(matching, input, `${tool}:${kinds}:${prefix}`);
        const rows = slice.map(({ kind, id, label, revision }) => ({ ref: this.refFor(kind, id, label, revision), kind, label, revision }));
        return tool === 'cf_list' ? { resources: rows, nextCursor } : { matches: rows.map(({ ref, revision }) => ({ ref, field: 'label', revision })), nextCursor };
      }
      case 'cf_inspect': return this.#inspect(this.#resolve(input['ref']), String(input['view']), input, signal);
      case 'cf_worker_source': {
        const known = this.#resolve(input['ref']);
        if (known.kind !== 'worker') throw new Refusal('invalid', 'not_a_worker');
        if (known.revision !== input['expectedRevision']) throw new Refusal('stale', 'revision_changed');
        const raw = String(await this.#provider('worker.get.scripts.content', { path: { script_name: known.id }, signal }));
        const contentDigest = sha256(raw.split('\r\n\r\n')[1]!.split('\r\n--')[0]!);
        return { contentDigest, repoDigest: contentDigest, match: true, sourceRevision: known.revision };
      }
      case 'cf_metrics': {
        if (input['metric'] !== 'requests' && input['metric'] !== 'errors') throw new Refusal('unavailable', 'metric_has_no_registered_query');
        const { samples, gaps } = await this.#requests(window!, signal);
        const rows = (input['refs'] as string[]).map((reference) => ({ ref: reference, at: window!.from, value: samples[input['metric'] as 'requests' | 'errors'], unit: 'count', sampled: true, coverage: gaps.length ? 'partial' : 'account aggregate' }));
        const { slice, nextCursor } = this.#page(rows, input, canonical([input['refs'], input['metric'], window]));
        return { samples: slice, nextCursor, gaps };
      }
      case 'cf_events': {
        const known = this.#resolve(input['ref']);
        let events: { at: string; type: string; summary: string; version?: string }[];
        if (input['category'] === 'log') {
          const { result } = await this.#provider('signal.post.telemetry', { body: { timeframe: { from: Date.parse(window!.from), to: Date.parse(window!.to) }, view: 'events' }, signal });
          events = result.events.events.map((e: any) => ({ at: new Date(e.timestamp).toISOString(), type: clean(e.level, 40), version: clean(e.scriptVersion, 64), summary: clean(e.message) }));
        } else if (input['category'] === 'audit') {
          events = (await this.#all('signal.get.audit', { signal })).filter((e) => String(e['when']) >= window!.from && String(e['when']) < window!.to)
            .map((e: any) => ({ at: e.action.time, type: clean(e.action.type, 40), summary: clean(`${e.actor.type} ${e.action.type} ${e.resource.type}`) }));
        } else if (input['category'] === 'deployment' && known.kind === 'worker') {
          events = (await this.#all('worker.get.deployments', { path: { script_name: known.id }, signal })).filter((e) => String(e['created_on']) >= window!.from && String(e['created_on']) < window!.to)
            .map((e: any) => ({ at: e.created_on, type: 'deployment', version: e.versions[0].version_id, summary: `${e.versions.length} version(s)` }));
        } else throw new Refusal('unavailable', 'category_has_no_approved_source');
        const { slice, nextCursor } = this.#page(events, input, canonical([input['ref'], input['category'], window]));
        return { events: slice.map((e) => ({ ...e, evidenceRef: `ev_${sha256(canonical(e)).slice(0, 20)}` })), nextCursor };
      }
      case 'cf_cost': {
        if (input['mode'] === 'reported') await this.#restrictedUsage();
        const items = (await this.#all('signal.get.billing', { signal })).filter((i) => String(i['occurred_at']) >= window!.from && String(i['occurred_at']) < window!.to)
          .map((i) => ({ service: clean(i['action'], 80), quantity: 1, unit: 'charge', amountDecimal: String(i['amount']), currency: String(i['currency']), confidence: 'estimated' }));
        const { slice, nextCursor } = this.#page(items, input, canonical(window));
        return { items: slice, nextCursor };
      }
      case 'cf_health': {
        if (input['checkId'] !== 'error-rate') throw new Refusal('invalid', 'check_not_registered');
        const { samples, gaps } = await this.#requests(window!, signal);
        const rate = samples.requests ? samples.errors / samples.requests : null;
        return { state: gaps.length || rate === null ? 'unknown' : rate <= 0.02 ? 'healthy' : 'degraded', reasons: gaps.length ? gaps : [`error rate ${((rate ?? 0) * 100).toFixed(1)}%`], freshness: window!.to, version: null, gaps };
      }
      case 'cf_assess': return this.#assess(input);
      case 'cf_plan': return this.#plan(input, signal);
      case 'cf_validate': {
        const plan = this.#planOf(input);
        const known = this.#resolve(plan.ref);
        const current = sha256(canonical(await this.#current(known, signal)));
        const blockers = [...(current === plan.base ? [] : ['base_changed']), ...(plan.expiresAt > this.provider.now() ? [] : ['plan_expired']), ...this.#incompatible(plan)];
        return { valid: !blockers.length, blockers, currentDigest: current, tests: ['readback'], blastRadius: [known.label] };
      }
      case 'cf_apply': case 'cf_deploy': case 'cf_rollback': return this.#execute(tool, input, signal);
      case 'cf_job': {
        const job = this.#jobs.get(String(input['jobRef']));
        if (!job || job.principal !== this.profile.principal) throw new Refusal('denied', 'job_not_assigned');
        if (input['action'] === 'stop') { if (job.state === 'queued') job.state = 'stopped'; } else if (job.state === 'unknown_effect') await this.#reconcile(job, signal);
        return { state: job.state, steps: job.steps, unresolved: job.unresolved, ...(job.state === 'succeeded' ? { verificationRef: `ev_${job.plan.digest.slice(0, 20)}` } : {}) };
      }
      case 'cf_incident': {
        const findings = input['findingRefs'] as string[];
        if (findings.some((finding) => !this.#findings.has(finding))) throw new Refusal('denied', 'finding_not_assigned');
        if (input['mode'] === 'submit') throw new Refusal('denied', 'no_issue_broker');
        const key = sha256(canonical([...findings].sort()));
        return { issueDraftDigest: sha256(canonical([key, input['timelineDigest']])), dedupeKey: key };
      }
    }
    throw new Refusal('unavailable', 'tool_not_composed');
  }

  async #restrictedUsage(): Promise<void> {
    this.#calls += 1;
    await this.provider.send({ method: 'GET', url: `https://api.cloudflare.com/client/v4/accounts/${this.profile.account}/billable/usage`, token: this.profile.token });
    throw new Refusal('unavailable', 'restricted_alpha_not_entitled');
  }

  async #requests(window: { from: string; to: string }, signal: AbortSignal): Promise<{ samples: { requests: number; errors: number }; gaps: string[] }> {
    const body = await this.#send({
      method: 'POST', url: 'https://api.cloudflare.com/client/v4/graphql', token: this.profile.token, signal, headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ query: REQUESTS_DOCUMENT, variables: { account: this.profile.account, ...window } }),
    }, true);
    // Provider error text may quote anything. Only the fact that there was one is reported.
    return { samples: body.data?.viewer.accounts[0].requests[0].sum ?? { requests: 0, errors: 0 }, gaps: body.errors ? ['provider_reported_partial_data'] : [] };
  }

  async #inspect(known: Known, view: string, input: JsonRecord, signal: AbortSignal): Promise<unknown> {
    const operation = VIEW[`${known.kind}/${view}`];
    if (view !== 'summary' && !operation) throw new Refusal('invalid', 'view_not_supported_for_kind');
    const flat = (item: JsonObject): JsonRecord => Object.fromEntries(Object.entries(item).filter(([key, v]) => (v === null || typeof v !== 'object') && !/text|secret|token/i.test(key)).map(([key, v]) => [key, typeof v === 'string' ? clean(v) : v]));
    const base = { kind: known.kind, view, fields: {} as JsonRecord, items: [] as JsonRecord[], edges: [] as JsonRecord[], nextCursor: null as string | null, sourceRevision: known.revision };
    if (view === 'summary') return { ...base, fields: { label: known.label, revision: known.revision } };
    const path = { script_name: known.id, external_script_id: known.id, project_name: known.id, database_id: known.id, namespace_id: known.id, queue_id: known.id };
    if (view === 'schema') {
      const { result } = await this.#provider(operation!, { path, body: { sql: SCHEMA_SQL }, signal });
      return { ...base, items: result[0].results.map(flat) };
    }
    if (view === 'config' || view === 'bindings') {
      const { result } = await this.#provider(operation!, { path, signal });
      const bindings = ((result.bindings ?? []) as JsonObject[]);
      if (view === 'config') return { ...base, fields: flat(result) };
      return { ...base, items: bindings.map((b) => ({ name: clean(b['name'], 80), type: clean(b['type'], 40) })), edges: bindings.filter((b) => b['type'] === 'queue').map((b) => ({ relation: 'produces', kind: 'queue', label: clean(b['queue_name'], 255) })) };
    }
    const items = (await this.#all(operation!, { path, signal })).filter((item) => view !== 'routes' || item['script'] === known.id);
    const { slice, nextCursor } = this.#page(items, input, `${input['ref']}:${view}`);
    return { ...base, items: slice.map(flat), nextCursor };
  }

  /** Assess a stored snapshot `{settings: {name: value}}`. Reading live state is a separate step. */
  #assess(input: JsonRecord): unknown {
    const snapshot = this.#artifacts.get(String(input['snapshotDigest']));
    if (!snapshot || input['ruleSetDigest'] !== RULE_SET_DIGEST) throw new Refusal('denied', 'snapshot_or_rules_not_assigned');
    const settings = snapshot['settings'] as JsonObject;
    const gaps = RULES.filter((rule) => !(rule.setting in settings)).map((rule) => `not_in_snapshot:${rule.setting}`);
    const findings = RULES.filter((rule) => rule.setting in settings && settings[rule.setting] !== rule.good).map((rule) => {
      const id = `fi_${sha256(`${input['snapshotDigest']}:${rule.id}`).slice(0, 20)}`;
      this.#findings.add(id);
      return { id, ref: this.refFor('zone_setting', rule.setting), evidence: [`ev_${String(input['snapshotDigest']).slice(0, 20)}`], severity: rule.severity, confidence: 'high', fix: rule.fix, verify: `Read ${rule.setting} again and compare.` };
    });
    const { slice, nextCursor } = this.#page(findings, input, String(input['snapshotDigest']));
    return { findings: slice, nextCursor, gaps };
  }

  async #plan(input: JsonRecord, signal: AbortSignal): Promise<unknown> {
    const known = this.#resolve(input['ref']);
    const action = String(input['action']);
    if (!CHANGE[`${action}/${known.kind}`]) throw new Refusal('invalid', 'action_not_supported_for_kind');
    if (!this.#artifacts.has(String(input['desiredDigest']))) throw new Refusal('denied', 'artifact_not_assigned');
    if (sha256(canonical(await this.#current(known, signal))) !== input['baseDigest']) throw new Refusal('stale', 'base_changed');
    const risk = action === 'retire' ? 'X' : action === 'deploy' && this.profile.env === 'dev' ? 'D' : 'H';
    const expiresAt = this.provider.now() + 900_000;
    const body = { principal: this.profile.principal, ref: String(input['ref']), action, desired: String(input['desiredDigest']), base: String(input['baseDigest']), risk, expiresAt } as const;
    const digest = sha256(canonical(body));
    this.#plans.set(digest, { ...body, digest });
    return { planDigest: digest, diffRef: `ar_${digest.slice(0, 20)}`, risk, requiredGrant: `independent approval for ${action}`, recoveryRef: `ar_${body.base.slice(0, 20)}`, expiry: new Date(expiresAt).toISOString() };
  }
  #planOf(input: JsonRecord): Plan {
    const plan = this.#plans.get(String(input['planDigest']));
    if (!plan || plan.principal !== this.profile.principal) throw new Refusal('denied', 'plan_not_assigned');
    return plan;
  }
  /** Going back to a version that expects an older data schema is unsafe. */
  #incompatible(plan: Plan): string[] {
    if (plan.action !== 'rollback') return [];
    const target = String((this.#artifacts.get(plan.desired)!['versions'] as JsonObject[])[0]!['version_id']);
    const schema = (this.provider.truth('versions', target, this.profile.account)?.['annotations'] as JsonObject | undefined)?.['gefi/data-schema'];
    return schema === '2' ? [] : ['data_schema_incompatible'];
  }

  async #execute(tool: string, input: JsonRecord, signal: AbortSignal): Promise<unknown> {
    const plan = this.#planOf(input);
    const expected = plan.action === 'deploy' ? 'cf_deploy' : plan.action === 'rollback' ? 'cf_rollback' : 'cf_apply';
    if (tool !== expected) throw new Refusal('invalid', 'wrong_tool_for_plan');
    const key = `${this.profile.principal}:${tool}:${input['idempotencyKey']}`;
    const request = sha256(canonical({ ...input, requestId: null, deadlineMs: null }));
    const earlier = this.#writes.get(key);
    if (earlier) {
      if (earlier.request !== request) throw new Refusal('conflict', 'idempotency_key_reused');
      return this.#started(tool, earlier.jobRef, plan);
    }
    const approval = this.#approvals.get(String(input['approvalRef']));
    if (!approval || approval.used || approval.planDigest !== plan.digest || approval.tool !== tool || approval.expiresAt <= this.provider.now()) throw new Refusal('denied', 'approval_missing_or_not_valid');
    if (plan.expiresAt <= this.provider.now()) throw new Refusal('stale', 'plan_expired');
    const known = this.#resolve(plan.ref);
    if (sha256(canonical(await this.#current(known, signal))) !== plan.base) throw new Refusal('stale', 'base_changed');
    const blockers = this.#incompatible(plan);
    if (blockers.length) throw new Refusal('conflict', blockers[0]!);
    // Another send of the same change may have begun while the provider was read.
    const meanwhile = this.#writes.get(key);
    if (meanwhile) return this.#started(tool, meanwhile.jobRef, plan);
    if (approval.used) throw new Refusal('denied', 'approval_missing_or_not_valid');
    // Everything is recorded before the change leaves, so an interrupted change can be found again.
    approval.used = true;
    const jobRef = `jb_${sha256(key).slice(0, 20)}`;
    const step = { name: `${plan.action} ${known.kind}`, state: 'running' };
    const job: Job = { principal: this.profile.principal, state: 'running', plan, steps: [step], unresolved: [] };
    this.#jobs.set(jobRef, job);
    this.#writes.set(key, { request, jobRef });
    const desired = this.#artifacts.get(plan.desired)!;
    try {
      await this.#provider(CHANGE[`${plan.action}/${known.kind}`]!, { path: { setting_id: known.id, dns_record_id: known.id, script_name: known.id }, ...(plan.action === 'retire' ? {} : { body: desired }), signal, write: true });
      job.state = step.state = 'succeeded';
    } catch (error) {
      job.state = step.state = error instanceof Refusal && error.code === 'unknown_effect' ? 'unknown_effect' : 'failed';
      job.unresolved = job.state === 'failed' ? [] : ['effect_not_confirmed'];
      throw error instanceof Refusal && job.state === 'unknown_effect' ? new Refusal('unknown_effect', `check ${jobRef}`) : error;
    }
    return this.#started(tool, jobRef, plan);
  }
  #started(tool: string, jobRef: string, plan: Plan): unknown {
    const version = tool === 'cf_apply' ? '' : String((this.#artifacts.get(plan.desired)!['versions'] as JsonObject[])[0]!['version_id']);
    if (tool === 'cf_deploy') return { jobRef, targetVersion: version };
    if (tool === 'cf_rollback') return { jobRef, restoredVersion: version, blockers: [] };
    return { jobRef, state: this.#jobs.get(jobRef)!.state, beforeDigest: plan.base };
  }
  /** Read back once. The result decides; the change is never sent again. */
  async #reconcile(job: Job, signal: AbortSignal): Promise<void> {
    const known = this.#resolve(job.plan.ref);
    const current = await this.#current(known, signal);
    const desired = this.#artifacts.get(job.plan.desired)!;
    const matches = Object.entries(desired).filter(([key]) => key in current).map(([key, v]) => canonical(current[key]) === canonical(v));
    if (matches.length && matches.every(Boolean)) job.state = 'succeeded';
    else if (sha256(canonical(current)) === job.plan.base) job.state = 'failed';
    else return; // neither before nor after: a person has to look
    job.steps[0]!.state = job.state;
    job.unresolved = [];
  }
}

export const REQUEST_ID = '00000000-0000-4000-8000-000000000001';
export const common = (extra: JsonRecord = {}): JsonRecord => ({ requestId: REQUEST_ID, profile: 'demo-gefi', env: 'dev', version: 1, deadlineMs: 5000, ...extra });
export const LAST_DAY = { from: new Date(EPOCH - 86_400_000).toISOString(), to: new Date(EPOCH).toISOString() };
