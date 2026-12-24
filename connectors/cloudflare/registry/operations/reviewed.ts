/**
 * The reviewed operation list (issue #60). Adding a provider endpoint here is a code change with a review; nothing is
 * picked up from an API schema by itself.
 *
 * Columns: id, family, privilege, method, path, candidate permission (null when unconfirmed), SDK method (null when the
 * SDK has none). `accounts.tokens.verify` and `user.tokens.verify` check the current credential and need no role.
 */
import type { Privilege } from "../../contracts/v1/tools.ts";

export type Family =
  | "scope" | "worker" | "state" | "compute" | "edge" | "signal"
  | "release" | "storage_change" | "edge_change" | "retire";
export type Method = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
type Row = readonly [string, Family, Privilege, Method, string, string | null, string | null];

export const REST_ROWS = [
  ["accounts.list", "scope", "R", "GET", "/accounts", null, "accounts.list"],
  ["accounts.get", "scope", "R", "GET", "/accounts/{account_id}", "Account Settings Read", "accounts.get"],
  ["zones.list", "scope", "R", "GET", "/zones", "Zone Zone Read", "zones.list"],
  ["zones.get", "scope", "R", "GET", "/zones/{zone_id}", "Zone Read", "zones.get"],
  ["registrar.registrations.list", "scope", "R", "GET", "/accounts/{account_id}/registrar/registrations", null, "registrar.registrations.list"],
  ["accounts.tokens.verify", "scope", "S", "GET", "/accounts/{account_id}/tokens/verify", "self verify", "accounts.tokens.verify"],
  ["user.tokens.verify", "scope", "S", "GET", "/user/tokens/verify", "self verify", "user.tokens.verify"],
  ["workers.scripts.list", "worker", "R", "GET", "/accounts/{account_id}/workers/scripts", "Workers Metadata Read-Only", "workers.scripts.list"],
  ["workers.settings.get", "worker", "R", "GET", "/accounts/{account_id}/workers/scripts/{script_name}/settings", "Workers Metadata Read-Only", "workers.scripts.scriptAndVersionSettings.get"],
  ["workers.scripts.content", "worker", "S", "GET", "/accounts/{account_id}/workers/scripts/{script_name}", "Individual Workers Content Read-Only", "workers.scripts.get"],
  ["workers.versions.list", "worker", "R", "GET", "/accounts/{account_id}/workers/scripts/{script_name}/versions", "Workers Metadata Read-Only", "workers.scripts.versions.list"],
  ["workers.versions.get", "worker", "S", "GET", "/accounts/{account_id}/workers/scripts/{script_name}/versions/{version_id}", "Workers Scripts Read", "workers.scripts.versions.get"],
  ["workers.deployments.list", "worker", "R", "GET", "/accounts/{account_id}/workers/scripts/{script_name}/deployments", "Workers Metadata Read-Only", "workers.scripts.deployments.list"],
  ["workers.deployments.get", "worker", "R", "GET", "/accounts/{account_id}/workers/scripts/{script_name}/deployments/{deployment_id}", "Workers Metadata Read-Only", "workers.scripts.deployments.get"],
  ["workers.domains.list", "worker", "R", "GET", "/accounts/{account_id}/workers/domains", "Workers Metadata Read-Only", "workers.domains.list"],
  ["workers.routes.list", "worker", "R", "GET", "/zones/{zone_id}/workers/routes", "Workers Routes Read", "workers.routes.list"],
  ["workers.builds.list", "worker", "R", "GET", "/accounts/{account_id}/builds/workers/{external_script_id}/builds", "Workers CI Read", null],
  ["pages.projects.list", "worker", "R", "GET", "/accounts/{account_id}/pages/projects", "Pages Metadata Read", "pages.projects.list"],
  ["pages.deployments.list", "worker", "R", "GET", "/accounts/{account_id}/pages/projects/{project_name}/deployments", "Pages Metadata Read", "pages.projects.deployments.list"],
  ["pages.deployments.get", "worker", "R", "GET", "/accounts/{account_id}/pages/projects/{project_name}/deployments/{deployment_id}", "Pages Metadata Read", "pages.projects.deployments.get"],
  ["d1.databases.list", "state", "R", "GET", "/accounts/{account_id}/d1/database", "D1 Metadata Read", "d1.database.list"],
  ["d1.databases.get", "state", "R", "GET", "/accounts/{account_id}/d1/database/{database_id}", "D1 Metadata Read", "d1.database.get"],
  ["d1.query.read", "state", "S", "POST", "/accounts/{account_id}/d1/database/{database_id}/query", "D1 Read", "d1.database.query"],
  ["r2.buckets.list", "state", "R", "GET", "/accounts/{account_id}/r2/buckets", "Workers R2 Storage Metadata Read", "r2.buckets.list"],
  ["r2.buckets.get", "state", "R", "GET", "/accounts/{account_id}/r2/buckets/{bucket_name}", null, "r2.buckets.get"],
  ["kv.namespaces.list", "state", "R", "GET", "/accounts/{account_id}/storage/kv/namespaces", "Workers KV Storage Metadata Read", "kv.namespaces.list"],
  ["kv.keys.list", "state", "S", "GET", "/accounts/{account_id}/storage/kv/namespaces/{namespace_id}/keys", "Workers KV Storage Read", "kv.namespaces.keys.list"],
  ["queues.list", "state", "R", "GET", "/accounts/{account_id}/queues", "Queues Metadata Read", "queues.list"],
  ["queues.get", "state", "R", "GET", "/accounts/{account_id}/queues/{queue_id}", "Queues Metadata Read", "queues.get"],
  ["queues.consumers.list", "state", "R", "GET", "/accounts/{account_id}/queues/{queue_id}/consumers", "Queues Metadata Read", "queues.consumers.list"],
  ["durable_objects.namespaces.list", "state", "R", "GET", "/accounts/{account_id}/workers/durable_objects/namespaces", "Workers Metadata Read-Only", "durableObjects.namespaces.list"],
  ["vectorize.indexes.list", "compute", "R", "GET", "/accounts/{account_id}/vectorize/v2/indexes", "Vectorize Read", "vectorize.indexes.list"],
  ["ai.models.list", "compute", "R", "GET", "/accounts/{account_id}/ai/models/search", "Workers AI Metadata Read", "ai.models.list"],
  ["ai_gateway.gateways.list", "compute", "R", "GET", "/accounts/{account_id}/ai-gateway/gateways", "AI Gateway Metadata Read", "aiGateway.list"],
  ["workflows.list", "compute", "R", "GET", "/accounts/{account_id}/workflows", "Workers Metadata Read-Only", "workflows.list"],
  ["containers.applications.list", "compute", "R", "GET", "/accounts/{account_id}/containers/applications", null, "containers.applications.list"],
  ["dns.records.list", "edge", "R", "GET", "/zones/{zone_id}/dns_records", "DNS Read", "dns.records.list"],
  ["dns.records.get", "edge", "R", "GET", "/zones/{zone_id}/dns_records/{dns_record_id}", "DNS Read", "dns.records.get"],
  ["zones.settings.get", "edge", "R", "GET", "/zones/{zone_id}/settings/{setting_id}", "Zone Settings Read", "zones.settings.get"],
  ["zones.rulesets.list", "edge", "R", "GET", "/zones/{zone_id}/rulesets", "Zone WAF Read", "rulesets.list"],
  ["zones.rulesets.entrypoint", "edge", "R", "GET", "/zones/{zone_id}/rulesets/phases/{ruleset_phase}/entrypoint", "Zone WAF Read", "rulesets.phases.get"],
  ["zones.rulesets.get", "edge", "R", "GET", "/zones/{zone_id}/rulesets/{ruleset_id}", "Zone WAF Read", "rulesets.get"],
  ["accounts.rulesets.list", "edge", "R", "GET", "/accounts/{account_id}/rulesets", "Account WAF Read", "rulesets.list"],
  ["accounts.rulesets.get", "edge", "R", "GET", "/accounts/{account_id}/rulesets/{ruleset_id}", "Account WAF Read", "rulesets.get"],
  ["access.apps.list", "edge", "R", "GET", "/accounts/{account_id}/access/apps", "Access: Apps Read", "zeroTrust.access.applications.list"],
  ["access.policies.list", "edge", "R", "GET", "/accounts/{account_id}/access/policies", "Access: Policies Read", "zeroTrust.access.policies.list"],
  ["gateway.rules.list", "edge", "R", "GET", "/accounts/{account_id}/gateway/rules", "Zero Trust Read", "zeroTrust.gateway.rules.list"],
  ["api_gateway.configuration.get", "edge", "R", "GET", "/zones/{zone_id}/api_gateway/configuration", "Domain API Gateway Read", "apiGateway.configurations.get"],
  ["api_gateway.operations.list", "edge", "R", "GET", "/zones/{zone_id}/api_gateway/operations", "Domain API Gateway Read", "apiGateway.operations.list"],
  ["accounts.audit.list", "signal", "S", "GET", "/accounts/{account_id}/logs/audit", "Audit Logs Read", "accounts.logs.audit.list"],
  ["workers.telemetry.query", "signal", "S", "POST", "/accounts/{account_id}/workers/observability/telemetry/query", "Workers Observability Write", "workers.observability.telemetry.query"],
  ["queues.metrics.get", "signal", "R", "GET", "/accounts/{account_id}/queues/{queue_id}/metrics", "Queues Metadata Read", "queues.getMetrics"],
  ["billing.history.list", "signal", "S", "GET", "/accounts/{account_id}/billing/history", "Billing Read", "billing.history.list"],
  ["billing.subscriptions.list", "signal", "S", "GET", "/accounts/{account_id}/subscriptions", "Billing Read", "accounts.subscriptions.get"],
  ["workers.versions.create", "release", "D", "POST", "/accounts/{account_id}/workers/scripts/{script_name}/versions", "Workers Scripts Write", "workers.scripts.versions.create"],
  ["workers.deployments.create", "release", "D", "POST", "/accounts/{account_id}/workers/scripts/{script_name}/deployments", "Workers Scripts Write", "workers.scripts.deployments.create"],
  ["workers.settings.edit", "release", "D", "PATCH", "/accounts/{account_id}/workers/scripts/{script_name}/settings", "Workers Scripts Write", "workers.scripts.scriptAndVersionSettings.edit"],
  ["workers.secrets.put", "release", "H", "PUT", "/accounts/{account_id}/workers/scripts/{script_name}/secrets", "Workers Scripts Write", "workers.scripts.secrets.update"],
  ["workers.routes.create", "release", "H", "POST", "/zones/{zone_id}/workers/routes", "Workers Routes Write", "workers.routes.create"],
  ["workers.routes.update", "release", "H", "PUT", "/zones/{zone_id}/workers/routes/{route_id}", "Workers Routes Write", "workers.routes.update"],
  ["workers.domains.put", "release", "H", "PUT", "/accounts/{account_id}/workers/domains", "Workers Scripts Write", "workers.domains.update"],
  ["d1.databases.create", "storage_change", "D", "POST", "/accounts/{account_id}/d1/database", "D1 Write", "d1.database.create"],
  ["d1.databases.edit", "storage_change", "D", "PATCH", "/accounts/{account_id}/d1/database/{database_id}", "D1 Write", "d1.database.edit"],
  ["d1.query.write", "storage_change", "H", "POST", "/accounts/{account_id}/d1/database/{database_id}/query", "D1 Write", "d1.database.query"],
  ["r2.buckets.create", "storage_change", "D", "POST", "/accounts/{account_id}/r2/buckets", "Workers R2 Storage Write", "r2.buckets.create"],
  ["r2.buckets.edit", "storage_change", "D", "PATCH", "/accounts/{account_id}/r2/buckets/{bucket_name}", null, "r2.buckets.edit"],
  ["kv.namespaces.create", "storage_change", "D", "POST", "/accounts/{account_id}/storage/kv/namespaces", "Workers KV Storage Write", "kv.namespaces.create"],
  ["kv.namespaces.update", "storage_change", "D", "PUT", "/accounts/{account_id}/storage/kv/namespaces/{namespace_id}", "Workers KV Storage Write", "kv.namespaces.update"],
  ["queues.create", "storage_change", "D", "POST", "/accounts/{account_id}/queues", "Queues Write", "queues.create"],
  ["queues.edit", "storage_change", "D", "PATCH", "/accounts/{account_id}/queues/{queue_id}", "Queues Write", "queues.edit"],
  ["queues.consumers.create", "storage_change", "D", "POST", "/accounts/{account_id}/queues/{queue_id}/consumers", "Queues Write", "queues.consumers.create"],
  ["dns.records.create", "edge_change", "H", "POST", "/zones/{zone_id}/dns_records", "DNS Write", "dns.records.create"],
  ["dns.records.edit", "edge_change", "H", "PATCH", "/zones/{zone_id}/dns_records/{dns_record_id}", "DNS Write", "dns.records.edit"],
  ["zones.settings.edit", "edge_change", "H", "PATCH", "/zones/{zone_id}/settings/{setting_id}", "Zone Settings Write", "zones.settings.edit"],
  ["zones.rulesets.update", "edge_change", "H", "PUT", "/zones/{zone_id}/rulesets/{ruleset_id}", "Zone WAF Write", "rulesets.update"],
  ["accounts.rulesets.update", "edge_change", "H", "PUT", "/accounts/{account_id}/rulesets/{ruleset_id}", "Account WAF Write", "rulesets.update"],
  ["access.apps.update", "edge_change", "H", "PUT", "/accounts/{account_id}/access/apps/{app_id}", "Access: Apps Write", "zeroTrust.access.applications.update"],
  ["access.policies.update", "edge_change", "H", "PUT", "/accounts/{account_id}/access/policies/{policy_id}", "Access: Policies Write", "zeroTrust.access.policies.update"],
  ["dns.records.delete", "retire", "X", "DELETE", "/zones/{zone_id}/dns_records/{dns_record_id}", "DNS Write", "dns.records.delete"],
  ["workers.routes.delete", "retire", "X", "DELETE", "/zones/{zone_id}/workers/routes/{route_id}", "Workers Routes Write", "workers.routes.delete"],
  ["workers.scripts.delete", "retire", "X", "DELETE", "/accounts/{account_id}/workers/scripts/{script_name}", "Workers Scripts Write", "workers.scripts.delete"],
  ["d1.databases.delete", "retire", "X", "DELETE", "/accounts/{account_id}/d1/database/{database_id}", "D1 Write", "d1.database.delete"],
  ["r2.buckets.delete", "retire", "X", "DELETE", "/accounts/{account_id}/r2/buckets/{bucket_name}", "Workers R2 Storage Write", "r2.buckets.delete"],
  ["kv.namespaces.delete", "retire", "X", "DELETE", "/accounts/{account_id}/storage/kv/namespaces/{namespace_id}", "Workers KV Storage Write", "kv.namespaces.delete"],
  ["queues.delete", "retire", "X", "DELETE", "/accounts/{account_id}/queues/{queue_id}", "Queues Write", "queues.delete"],
] as const satisfies readonly Row[];
export type RestOperationId = (typeof REST_ROWS)[number][0];

/** Reasons to hold back an operation although the schema has it. */
export const HOLDS: Readonly<Partial<Record<RestOperationId, readonly ["gated" | "unavailable", string]>>> = {
  "workers.scripts.content": ["gated", "Returns Worker source. Only a digest may leave the connector."],
  "workers.versions.get": ["gated", "Can include bindings and code references."],
  "d1.query.read": ["gated", "A query endpoint. Only reviewed schema templates may use it."],
  "workers.telemetry.query": [
    "gated",
    "Issue #60 found write roles only. The pinned schema now also lists read roles, which needs a review.",
  ],
  "billing.history.list": ["gated", "Needs an explicit billing grant."],
  "billing.subscriptions.list": ["gated", "Needs an explicit billing grant."],
};
