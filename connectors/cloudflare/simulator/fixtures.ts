/** One valid request for every registered operation, plus the named failure scenarios. */

import { OPERATIONS, PROTOCOLS, type Operation } from './operations.ts';
import type { FaultKind, ProviderRequest, Scenario, SimulatedProvider } from './provider.ts';
import { ACCOUNT, EPOCH, fakeId, fakeUuid, REQUESTS_DOCUMENT, MIGRATION_SQL, SCHEMA_SQL, ZONE, type JsonObject } from './world.ts';

const API = 'https://api.cloudflare.com/client/v4';
const id = (name: string): string => fakeId(`a:${name}`);
const uuid = (name: string): string => fakeUuid(`a:${name}`);
const PARAMETERS: Readonly<Record<string, string>> = {
  account_id: ACCOUNT.a, zone_id: ZONE.a, script_name: 'worker-a', external_script_id: id('tag'), version_id: uuid('v3'),
  deployment_id: uuid('deploy-v3'), project_name: 'pages-a', database_id: uuid('db'), bucket_name: 'bucket-a', namespace_id: id('kv'),
  queue_id: id('queue'), dns_record_id: id('dns-old'), setting_id: 'min_tls_version', ruleset_phase: 'http_request_firewall_custom',
  app_id: uuid('app'), policy_id: uuid('policy'), route_id: id('route'),
};
const BODIES: Readonly<Record<string, JsonObject>> = {
  'state.post.d1.query': { sql: SCHEMA_SQL },
  'storage_change.post.d1.query': { sql: MIGRATION_SQL },
  'signal.post.telemetry': { timeframe: { from: EPOCH - 3_600_000, to: EPOCH }, view: 'events' },
  'release.post.deployments': { strategy: 'percentage', versions: [{ version_id: uuid('v2'), percentage: 100 }] },
  'release.put.secrets': { name: 'SIGNING_KEY', text: 'synthetic-value', type: 'secret_text' },
  'release.post.routes': { pattern: 'zone-a.example/new/*', script: 'worker-a' },
  'release.put.domains': { hostname: 'new.zone-a.example', service: 'worker-a', zone_id: ZONE.a },
  'storage_change.post.d1': { name: 'db-new' },
  'storage_change.post.r2': { name: 'bucket-new' },
  'storage_change.post.kv': { title: 'kv-new' },
  'storage_change.post.queues': { queue_name: 'queue-new' },
  'storage_change.post.consumers': { type: 'worker', script_name: 'worker-b' },
  'edge_change.post.dns': { type: 'TXT', name: 'new.zone-a.example', content: 'synthetic', ttl: 300 },
};
export const MULTIPART = '--b\r\ncontent-disposition: form-data; name="metadata"\r\n\r\n{"main_module":"index.js"}\r\n--b--\r\n';

export const MULTIPART_SETTINGS = '--b\r\ncontent-disposition: form-data; name="settings"\r\n\r\n{"logpush":true}\r\n--b--\r\n';

/** `foreign` targets the second project, which the token does not cover. */
export function requestFor(operation: Operation, token: string, foreign = false): ProviderRequest {
  const path = operation.path.replace(/\{(\w+)\}/g, (_, name: string) =>
    foreign && name === 'account_id' ? ACCOUNT.b : foreign && name === 'zone_id' ? ZONE.b
      : name === 'deployment_id' && operation.collection === 'pages_deployments' ? uuid('pages-deploy')
      : name === 'ruleset_id' ? id(operation.collection === 'account_rulesets' ? 'acl' : 'waf') : PARAMETERS[name]!);
  const base = { method: operation.method, url: API + path, token };
  if (operation.method === 'GET' || operation.method === 'DELETE') return base;
  if (operation.behaviour === 'upload' || operation.collection === 'script_settings') {
    return { ...base, headers: { 'content-type': 'multipart/form-data; boundary=b' }, body: operation.behaviour === 'upload' ? MULTIPART : MULTIPART_SETTINGS };
  }
  if (operation.id === 'storage_change.patch.r2') return { ...base, headers: { 'cf-r2-storage-class': 'InfrequentAccess' } };
  return { ...base, headers: { 'content-type': 'application/json' }, body: JSON.stringify(BODIES[operation.id] ?? { note: 'synthetic' }) };
}

export function graphqlRequest(token: string, account = ACCOUNT.a): ProviderRequest {
  const variables = { account, from: '2025-12-31T00:00:00Z', to: '2026-01-01T00:00:00Z' };
  return { method: 'POST', url: `${API}/graphql`, token, headers: { 'content-type': 'application/json' }, body: JSON.stringify({ query: REQUESTS_DOCUMENT, variables }) };
}

export const objectsRequest = (token: string, query = ''): ProviderRequest =>
  ({ method: 'GET', url: `https://${ACCOUNT.a}.r2.cloudflarestorage.com/bucket-a?list-type=2${query}`, token });

export const labelOf = (operation: Operation): string => operation.permission ?? `unconfirmed:${operation.id}`;

/** A token for project A with every label, for coverage only. Real roles are narrow. */
export function coverageToken(provider: SimulatedProvider): string {
  return provider.issueToken('coverage', {
    permissions: [...new Set([...OPERATIONS.map(labelOf), ...PROTOCOLS.map((p) => p.permission)])], accounts: [ACCOUNT.a], zones: [ZONE.a],
  });
}

const FAULTS: readonly FaultKind[] = [
  'rate_limited', 'server_error', 'connection_reset', 'lost_acknowledgement', 'partial_apply', 'timeout', 'malformed', 'wrong_type',
  'missing_result', 'cursor_loop', 'token_expired', 'graphql_partial', 'clock_skew',
];
export const SCENARIOS: Readonly<Record<string, Scenario>> = {
  healthy: { name: 'healthy', seed: 1 },
  ...Object.fromEntries(FAULTS.map((kind) => [kind, { name: kind, seed: 1, faults: [{ kind, operation: '*' }] }])),
  throttling_storm: { name: 'throttling_storm', seed: 1, faults: [{ kind: 'rate_limited', operation: '*', times: 1000 }] },
  low_quota: { name: 'low_quota', seed: 1, requestsPerFiveMinutes: 3 },
  stale_replica: { name: 'stale_replica', seed: 1, replicaLagMs: 10_000 },
  retired_method: { name: 'retired_method', seed: 1, drift: { retired: ['worker.get.scripts'] } },
  new_required_argument: { name: 'new_required_argument', seed: 1, drift: { requiredQuery: { 'worker.get.versions': 'deployable' } } },
  removed_role: { name: 'removed_role', seed: 1, drift: { permission: { 'edge.get.dns': 'DNS Read v2' } } },
  large_inventory: { name: 'large_inventory', seed: 1, extraScripts: 10_000 },
};
