/**
 * The 85 provider mappings of model issue #60, as fixtures for the simulator.
 * The sixth column holds the query parameters that the simulator really honours. It refuses every other one.
 *
 * This is not the connector's register. Session A owns that in `registry/`; `evaluation/drift.ts` compares the two.
 * `permission: null` means that the issue lists the permission as unconfirmed, so the operation starts disabled.
 */

export type Behaviour =
  | 'list' | 'item' | 'phase' | 'source' | 'verify' | 'query' | 'telemetry'
  | 'create' | 'replace' | 'merge' | 'upsert' | 'delete' | 'secret' | 'upload' | 'deploy';

export interface Operation {
  readonly id: string;
  readonly family: string;
  readonly method: string;
  readonly path: string;
  readonly permission: string | null;
  /** Query parameters that change the answer here. */
  readonly paging: readonly string[];
  readonly behaviour: Behaviour;
  readonly collection: string;
  /** Key that wraps the list inside `result`, where the provider nests it. */
  readonly wrap: string | null;
}

type Row = readonly [string, string, string, string, string | null, string, Behaviour, string, string | null];

const ROWS: readonly Row[] = [
  ['scope.get.accounts', 'scope', 'GET', '/accounts', null, 'page per_page', 'list', 'accounts', null],
  ['scope.get.accounts.item', 'scope', 'GET', '/accounts/{account_id}', 'Account Settings Read', '', 'item', 'accounts', null],
  ['scope.get.zones', 'scope', 'GET', '/zones', 'Zone Zone Read', 'account.id page per_page', 'list', 'zones', null],
  ['scope.get.zones.item', 'scope', 'GET', '/zones/{zone_id}', 'Zone Read', '', 'item', 'zones', null],
  ['scope.get.registrations', 'scope', 'GET', '/accounts/{account_id}/registrar/registrations', null, 'cursor per_page', 'list', 'registrations', null],
  ['scope.get.verify_account', 'scope', 'GET', '/accounts/{account_id}/tokens/verify', 'self verify', '', 'verify', 'account', null],
  ['scope.get.verify_user', 'scope', 'GET', '/user/tokens/verify', 'self verify', '', 'verify', 'user', null],
  ['worker.get.scripts', 'worker', 'GET', '/accounts/{account_id}/workers/scripts', 'Workers Metadata Read-Only', '', 'list', 'scripts', null],
  ['worker.get.script_settings.item', 'worker', 'GET', '/accounts/{account_id}/workers/scripts/{script_name}/settings', 'Workers Metadata Read-Only', '', 'item', 'script_settings', null],
  ['worker.get.scripts.content', 'worker', 'GET', '/accounts/{account_id}/workers/scripts/{script_name}', 'Individual Workers Content Read-Only', '', 'source', 'scripts', null],
  ['worker.get.versions', 'worker', 'GET', '/accounts/{account_id}/workers/scripts/{script_name}/versions', 'Workers Metadata Read-Only', 'page per_page', 'list', 'versions', 'items'],
  ['worker.get.versions.item', 'worker', 'GET', '/accounts/{account_id}/workers/scripts/{script_name}/versions/{version_id}', 'Workers Scripts Read', '', 'item', 'versions', null],
  ['worker.get.deployments', 'worker', 'GET', '/accounts/{account_id}/workers/scripts/{script_name}/deployments', 'Workers Metadata Read-Only', 'since until page per_page', 'list', 'deployments', 'deployments'],
  ['worker.get.deployments.item', 'worker', 'GET', '/accounts/{account_id}/workers/scripts/{script_name}/deployments/{deployment_id}', 'Workers Metadata Read-Only', '', 'item', 'deployments', null],
  ['worker.get.domains', 'worker', 'GET', '/accounts/{account_id}/workers/domains', 'Workers Metadata Read-Only', '', 'list', 'domains', null],
  ['worker.get.routes', 'worker', 'GET', '/zones/{zone_id}/workers/routes', 'Workers Routes Read', '', 'list', 'routes', null],
  ['worker.get.builds', 'worker', 'GET', '/accounts/{account_id}/builds/workers/{external_script_id}/builds', 'Workers CI Read', 'page per_page', 'list', 'builds', null],
  ['worker.get.pages', 'worker', 'GET', '/accounts/{account_id}/pages/projects', 'Pages Metadata Read', 'page per_page', 'list', 'pages', null],
  ['worker.get.pages_deployments', 'worker', 'GET', '/accounts/{account_id}/pages/projects/{project_name}/deployments', 'Pages Metadata Read', 'page per_page', 'list', 'pages_deployments', null],
  ['worker.get.pages_deployments.item', 'worker', 'GET', '/accounts/{account_id}/pages/projects/{project_name}/deployments/{deployment_id}', 'Pages Metadata Read', '', 'item', 'pages_deployments', null],
  ['state.get.d1', 'state', 'GET', '/accounts/{account_id}/d1/database', 'D1 Metadata Read', 'page per_page', 'list', 'd1', null],
  ['state.get.d1.item', 'state', 'GET', '/accounts/{account_id}/d1/database/{database_id}', 'D1 Metadata Read', '', 'item', 'd1', null],
  ['state.post.d1.query', 'state', 'POST', '/accounts/{account_id}/d1/database/{database_id}/query', 'D1 Read', '', 'query', 'd1', null],
  ['state.get.r2', 'state', 'GET', '/accounts/{account_id}/r2/buckets', 'Workers R2 Storage Metadata Read', 'start_after per_page cursor', 'list', 'r2', 'buckets'],
  ['state.get.r2.item', 'state', 'GET', '/accounts/{account_id}/r2/buckets/{bucket_name}', null, '', 'item', 'r2', null],
  ['state.get.kv', 'state', 'GET', '/accounts/{account_id}/storage/kv/namespaces', 'Workers KV Storage Metadata Read', 'page per_page', 'list', 'kv', null],
  ['state.get.kv_keys', 'state', 'GET', '/accounts/{account_id}/storage/kv/namespaces/{namespace_id}/keys', 'Workers KV Storage Read', 'limit cursor', 'list', 'kv_keys', null],
  ['state.get.queues', 'state', 'GET', '/accounts/{account_id}/queues', 'Queues Metadata Read', 'page per_page', 'list', 'queues', null],
  ['state.get.queues.item', 'state', 'GET', '/accounts/{account_id}/queues/{queue_id}', 'Queues Metadata Read', '', 'item', 'queues', null],
  ['state.get.consumers', 'state', 'GET', '/accounts/{account_id}/queues/{queue_id}/consumers', 'Queues Metadata Read', '', 'list', 'consumers', null],
  ['state.get.durable_objects', 'state', 'GET', '/accounts/{account_id}/workers/durable_objects/namespaces', 'Workers Metadata Read-Only', 'page per_page', 'list', 'durable_objects', null],
  ['compute.get.vectorize', 'compute', 'GET', '/accounts/{account_id}/vectorize/v2/indexes', 'Vectorize Read', '', 'list', 'vectorize', null],
  ['compute.get.ai_models', 'compute', 'GET', '/accounts/{account_id}/ai/models/search', 'Workers AI Metadata Read', 'per_page page', 'list', 'ai_models', null],
  ['compute.get.ai_gateways', 'compute', 'GET', '/accounts/{account_id}/ai-gateway/gateways', 'AI Gateway Metadata Read', 'page per_page', 'list', 'ai_gateways', null],
  ['compute.get.workflows', 'compute', 'GET', '/accounts/{account_id}/workflows', 'Workers Metadata Read-Only', 'per_page page', 'list', 'workflows', null],
  ['compute.get.containers', 'compute', 'GET', '/accounts/{account_id}/containers/applications', null, 'per_page page_token', 'list', 'containers', null],
  ['edge.get.dns', 'edge', 'GET', '/zones/{zone_id}/dns_records', 'DNS Read', 'cursor page per_page', 'list', 'dns', null],
  ['edge.get.dns.item', 'edge', 'GET', '/zones/{zone_id}/dns_records/{dns_record_id}', 'DNS Read', '', 'item', 'dns', null],
  ['edge.get.zone_settings.item', 'edge', 'GET', '/zones/{zone_id}/settings/{setting_id}', 'Zone Settings Read', '', 'item', 'zone_settings', null],
  ['edge.get.zone_rulesets', 'edge', 'GET', '/zones/{zone_id}/rulesets', 'Zone WAF Read', 'cursor per_page', 'list', 'zone_rulesets', null],
  ['edge.get.zone_rulesets.phase', 'edge', 'GET', '/zones/{zone_id}/rulesets/phases/{ruleset_phase}/entrypoint', 'Zone WAF Read', '', 'phase', 'zone_rulesets', null],
  ['edge.get.zone_rulesets.item', 'edge', 'GET', '/zones/{zone_id}/rulesets/{ruleset_id}', 'Zone WAF Read', '', 'item', 'zone_rulesets', null],
  ['edge.get.account_rulesets', 'edge', 'GET', '/accounts/{account_id}/rulesets', 'Account WAF Read', 'cursor per_page', 'list', 'account_rulesets', null],
  ['edge.get.account_rulesets.item', 'edge', 'GET', '/accounts/{account_id}/rulesets/{ruleset_id}', 'Account WAF Read', '', 'item', 'account_rulesets', null],
  ['edge.get.access_apps', 'edge', 'GET', '/accounts/{account_id}/access/apps', 'Access: Apps Read', 'page per_page', 'list', 'access_apps', null],
  ['edge.get.access_policies', 'edge', 'GET', '/accounts/{account_id}/access/policies', 'Access: Policies Read', 'page per_page', 'list', 'access_policies', null],
  ['edge.get.gateway_rules', 'edge', 'GET', '/accounts/{account_id}/gateway/rules', 'Zero Trust Read', '', 'list', 'gateway_rules', null],
  ['edge.get.api_gateway.item', 'edge', 'GET', '/zones/{zone_id}/api_gateway/configuration', 'Domain API Gateway Read', '', 'item', 'api_gateway', null],
  ['edge.get.api_operations', 'edge', 'GET', '/zones/{zone_id}/api_gateway/operations', 'Domain API Gateway Read', 'page per_page', 'list', 'api_operations', null],
  ['signal.get.audit', 'signal', 'GET', '/accounts/{account_id}/logs/audit', 'Audit Logs Read', 'since before limit cursor', 'list', 'audit', null],
  ['signal.post.telemetry', 'signal', 'POST', '/accounts/{account_id}/workers/observability/telemetry/query', 'Workers Observability Write', '', 'telemetry', 'telemetry', null],
  ['signal.get.queue_metrics.item', 'signal', 'GET', '/accounts/{account_id}/queues/{queue_id}/metrics', 'Queues Metadata Read', '', 'item', 'queue_metrics', null],
  ['signal.get.billing', 'signal', 'GET', '/accounts/{account_id}/billing/history', 'Billing Read', 'page per_page', 'list', 'billing', null],
  ['signal.get.subscriptions', 'signal', 'GET', '/accounts/{account_id}/subscriptions', 'Billing Read', 'page per_page', 'list', 'subscriptions', null],
  ['release.post.versions', 'release', 'POST', '/accounts/{account_id}/workers/scripts/{script_name}/versions', 'Workers Scripts Write', 'bindings_inherit', 'upload', 'versions', null],
  ['release.post.deployments', 'release', 'POST', '/accounts/{account_id}/workers/scripts/{script_name}/deployments', 'Workers Scripts Write', 'force', 'deploy', 'deployments', null],
  ['release.patch.script_settings', 'release', 'PATCH', '/accounts/{account_id}/workers/scripts/{script_name}/settings', 'Workers Scripts Write', '', 'merge', 'script_settings', null],
  ['release.put.secrets', 'release', 'PUT', '/accounts/{account_id}/workers/scripts/{script_name}/secrets', 'Workers Scripts Write', '', 'secret', 'secrets', null],
  ['release.post.routes', 'release', 'POST', '/zones/{zone_id}/workers/routes', 'Workers Routes Write', '', 'create', 'routes', null],
  ['release.put.routes', 'release', 'PUT', '/zones/{zone_id}/workers/routes/{route_id}', 'Workers Routes Write', '', 'replace', 'routes', null],
  ['release.put.domains', 'release', 'PUT', '/accounts/{account_id}/workers/domains', 'Workers Scripts Write', '', 'upsert', 'domains', null],
  ['storage_change.post.d1', 'storage change', 'POST', '/accounts/{account_id}/d1/database', 'D1 Write', '', 'create', 'd1', null],
  ['storage_change.patch.d1', 'storage change', 'PATCH', '/accounts/{account_id}/d1/database/{database_id}', 'D1 Write', '', 'merge', 'd1', null],
  ['storage_change.post.d1.query', 'storage change', 'POST', '/accounts/{account_id}/d1/database/{database_id}/query', 'D1 Write', '', 'query', 'd1', null],
  ['storage_change.post.r2', 'storage change', 'POST', '/accounts/{account_id}/r2/buckets', 'Workers R2 Storage Write', '', 'create', 'r2', null],
  ['storage_change.patch.r2', 'storage change', 'PATCH', '/accounts/{account_id}/r2/buckets/{bucket_name}', null, '', 'merge', 'r2', null],
  ['storage_change.post.kv', 'storage change', 'POST', '/accounts/{account_id}/storage/kv/namespaces', 'Workers KV Storage Write', '', 'create', 'kv', null],
  ['storage_change.put.kv', 'storage change', 'PUT', '/accounts/{account_id}/storage/kv/namespaces/{namespace_id}', 'Workers KV Storage Write', '', 'replace', 'kv', null],
  ['storage_change.post.queues', 'storage change', 'POST', '/accounts/{account_id}/queues', 'Queues Write', '', 'create', 'queues', null],
  ['storage_change.patch.queues', 'storage change', 'PATCH', '/accounts/{account_id}/queues/{queue_id}', 'Queues Write', '', 'merge', 'queues', null],
  ['storage_change.post.consumers', 'storage change', 'POST', '/accounts/{account_id}/queues/{queue_id}/consumers', 'Queues Write', '', 'create', 'consumers', null],
  ['edge_change.post.dns', 'edge change', 'POST', '/zones/{zone_id}/dns_records', 'DNS Write', '', 'create', 'dns', null],
  ['edge_change.patch.dns', 'edge change', 'PATCH', '/zones/{zone_id}/dns_records/{dns_record_id}', 'DNS Write', '', 'merge', 'dns', null],
  ['edge_change.patch.zone_settings', 'edge change', 'PATCH', '/zones/{zone_id}/settings/{setting_id}', 'Zone Settings Write', '', 'merge', 'zone_settings', null],
  ['edge_change.put.zone_rulesets', 'edge change', 'PUT', '/zones/{zone_id}/rulesets/{ruleset_id}', 'Zone WAF Write', 'dry_run', 'replace', 'zone_rulesets', null],
  ['edge_change.put.account_rulesets', 'edge change', 'PUT', '/accounts/{account_id}/rulesets/{ruleset_id}', 'Account WAF Write', 'dry_run', 'replace', 'account_rulesets', null],
  ['edge_change.put.access_apps', 'edge change', 'PUT', '/accounts/{account_id}/access/apps/{app_id}', 'Access: Apps Write', '', 'replace', 'access_apps', null],
  ['edge_change.put.access_policies', 'edge change', 'PUT', '/accounts/{account_id}/access/policies/{policy_id}', 'Access: Policies Write', '', 'replace', 'access_policies', null],
  ['retire.delete.dns', 'retire', 'DELETE', '/zones/{zone_id}/dns_records/{dns_record_id}', 'DNS Write', '', 'delete', 'dns', null],
  ['retire.delete.routes', 'retire', 'DELETE', '/zones/{zone_id}/workers/routes/{route_id}', 'Workers Routes Write', '', 'delete', 'routes', null],
  ['retire.delete.scripts', 'retire', 'DELETE', '/accounts/{account_id}/workers/scripts/{script_name}', 'Workers Scripts Write', '', 'delete', 'scripts', null],
  ['retire.delete.d1', 'retire', 'DELETE', '/accounts/{account_id}/d1/database/{database_id}', 'D1 Write', '', 'delete', 'd1', null],
  ['retire.delete.r2', 'retire', 'DELETE', '/accounts/{account_id}/r2/buckets/{bucket_name}', 'Workers R2 Storage Write', '', 'delete', 'r2', null],
  ['retire.delete.kv', 'retire', 'DELETE', '/accounts/{account_id}/storage/kv/namespaces/{namespace_id}', 'Workers KV Storage Write', '', 'delete', 'kv', null],
  ['retire.delete.queues', 'retire', 'DELETE', '/accounts/{account_id}/queues/{queue_id}', 'Queues Write', '', 'delete', 'queues', null],
];

export const OPERATIONS: readonly Operation[] = ROWS.map(
  ([id, family, method, path, permission, paging, behaviour, collection, wrap]) => ({
    id, family, method, path, permission, paging: paging ? paging.split(' ') : [], behaviour, collection, wrap,
  }),
);

/** Protocols outside the REST table. They are registered separately and have their own grants. */
export const PROTOCOLS = [
  { id: 'protocol.graphql', permission: 'Account Analytics Read' },
  { id: 'protocol.s3_list', permission: 'Object Read only' },
  { id: 'protocol.billable_usage', permission: 'Billing Read' },
] as const;

export const isWrite = (operation: Operation): boolean =>
  !['list', 'item', 'phase', 'source', 'verify', 'telemetry'].includes(operation.behaviour) &&
  operation.id !== 'state.post.d1.query';
