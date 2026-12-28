import type { ResourceKind } from "./types.ts";

/**
 * Read operations discovery uses, taken from the provider matrix in #60 (inspected 2026-12-24).
 *
 * `registry/operations` (Session A) is the authority. This table states what discovery expects of it, so a
 * conformance test can compare the two. `gated` means discovery refuses the call until the host confirms or approves
 * it. `not_used` means the row belongs to the read families but discovery has a narrower way or no need.
 */
export type Paging = "page" | "cursor" | "page_token" | "none";
export type OperationStatus = "supported" | "gated" | "not_used";
export type Gate = "unconfirmed_permission" | "source_approval" | "schema_approval" | "key_approval" | "prefix_approval" | "not_registered";

export interface Operation {
  readonly family: "scope" | "worker" | "state" | "compute" | "edge";
  readonly method: "GET" | "POST";
  readonly path: string;
  readonly permission: string;
  readonly paging: Paging;
  readonly kind: ResourceKind;
  readonly status: OperationStatus;
  readonly gate?: Gate;
}

const op = (
  family: Operation["family"],
  path: string,
  permission: string,
  paging: Paging,
  kind: ResourceKind,
  extra: Partial<Pick<Operation, "method" | "status" | "gate">> = {},
): Operation => ({ family, method: "GET", path, permission, paging, kind, status: "supported", ...extra });

const unconfirmed = { status: "gated", gate: "unconfirmed_permission" } as const;

export const OPERATIONS = {
  // Listing accounts would show other tenants. Discovery starts from granted aliases instead.
  "accounts.list": op("scope", "/accounts", "unconfirmed", "page", "account", { status: "not_used" }),
  "accounts.get": op("scope", "A", "Account Settings Read", "none", "account"),
  "zones.list": op("scope", "/zones", "Zone Zone Read", "page", "zone", { status: "not_used" }),
  "zones.get": op("scope", "Z", "Zone Read", "none", "zone"),
  "registrar.list": op("scope", "A/registrar/registrations", "unconfirmed", "cursor", "domain", unconfirmed),
  // Token checks belong to Session B's identity work.
  "tokens.verify_account": op("scope", "A/tokens/verify", "self verify", "none", "account", { status: "not_used" }),
  "tokens.verify_user": op("scope", "/user/tokens/verify", "self verify", "none", "account", { status: "not_used" }),

  "workers.list": op("worker", "A/workers/scripts", "Workers Metadata Read-Only", "none", "worker"),
  "workers.settings": op("worker", "A/workers/scripts/{script_name}/settings", "Workers Metadata Read-Only", "none", "binding"),
  "workers.source": op("worker", "A/workers/scripts/{script_name}", "Individual Workers Content Read-Only", "none", "worker", {
    status: "gated",
    gate: "source_approval",
  }),
  "workers.versions": op("worker", "A/workers/scripts/{script_name}/versions", "Workers Metadata Read-Only", "page", "version"),
  // Version details can carry bindings and code, and need a wider role than the list.
  "workers.version": op("worker", "A/workers/scripts/{script_name}/versions/{version_id}", "Workers Scripts Read", "none", "version", {
    status: "not_used",
  }),
  "workers.deployments": op("worker", "A/workers/scripts/{script_name}/deployments", "Workers Metadata Read-Only", "page", "deployment"),
  "workers.deployment": op(
    "worker",
    "A/workers/scripts/{script_name}/deployments/{deployment_id}",
    "Workers Metadata Read-Only",
    "none",
    "deployment",
    { status: "not_used" },
  ),
  "workers.domains": op("worker", "A/workers/domains", "Workers Metadata Read-Only", "none", "domain"),
  "workers.routes": op("worker", "Z/workers/routes", "Workers Routes Read", "none", "route"),
  "builds.list": op("worker", "A/builds/workers/{external_script_id}/builds", "Workers CI Read", "page", "build"),
  "pages.projects": op("worker", "A/pages/projects", "Pages Metadata Read", "page", "pages_project"),
  "pages.deployments": op("worker", "A/pages/projects/{project_name}/deployments", "Pages Metadata Read", "page", "deployment"),
  "pages.deployment": op("worker", "A/pages/projects/{project_name}/deployments/{deployment_id}", "Pages Metadata Read", "none", "deployment", {
    status: "not_used",
  }),

  "d1.list": op("state", "A/d1/database", "D1 Metadata Read", "page", "d1_database"),
  "d1.get": op("state", "A/d1/database/{database_id}", "D1 Metadata Read", "none", "d1_database"),
  "d1.schema": op("state", "A/d1/database/{database_id}/query", "D1 Read", "none", "d1_database", {
    method: "POST",
    status: "gated",
    gate: "schema_approval",
  }),
  "r2.list": op("state", "A/r2/buckets", "Workers R2 Storage Metadata Read", "cursor", "r2_bucket"),
  "r2.get": op("state", "A/r2/buckets/{bucket_name}", "unconfirmed", "none", "r2_bucket", unconfirmed),
  "kv.list": op("state", "A/storage/kv/namespaces", "Workers KV Storage Metadata Read", "page", "kv_namespace"),
  "kv.keys": op("state", "A/storage/kv/namespaces/{namespace_id}/keys", "Workers KV Storage Read", "cursor", "kv_namespace", {
    status: "gated",
    gate: "key_approval",
  }),
  "queues.list": op("state", "A/queues", "Queues Metadata Read", "page", "queue"),
  "queues.get": op("state", "A/queues/{queue_id}", "Queues Metadata Read", "none", "queue"),
  "queues.consumers": op("state", "A/queues/{queue_id}/consumers", "Queues Metadata Read", "none", "queue_consumer"),
  "durable_objects.list": op(
    "state",
    "A/workers/durable_objects/namespaces",
    "Workers Metadata Read-Only",
    "page",
    "durable_object_namespace",
  ),
  // Not a v4 path: #60 requires ListObjectsV2 through a separate bucket-bound read-only S3 principal.
  "r2.objects": op("state", "S3 ListObjectsV2", "bucket-bound read-only S3 principal", "cursor", "r2_bucket", {
    status: "gated",
    gate: "prefix_approval",
  }),

  "vectorize.list": op("compute", "A/vectorize/v2/indexes", "Vectorize Read", "none", "ai_service"),
  "ai.models": op("compute", "A/ai/models/search", "Workers AI Metadata Read", "page", "ai_service"),
  "ai_gateway.list": op("compute", "A/ai-gateway/gateways", "AI Gateway Metadata Read", "page", "ai_service"),
  "workflows.list": op("compute", "A/workflows", "Workers Metadata Read-Only", "page", "workflow"),
  "containers.list": op("compute", "A/containers/applications", "unconfirmed", "page_token", "container", unconfirmed),

  "dns.list": op("edge", "Z/dns_records", "DNS Read", "page", "dns_record"),
  "dns.get": op("edge", "Z/dns_records/{dns_record_id}", "DNS Read", "none", "dns_record"),
  "zone_settings.get": op("edge", "Z/settings/{setting_id}", "Zone Settings Read", "none", "zone"),
  "rulesets.zone_list": op("edge", "Z/rulesets", "Zone WAF Read", "cursor", "security_policy"),
  "rulesets.zone_entrypoint": op("edge", "Z/rulesets/phases/{ruleset_phase}/entrypoint", "Zone WAF Read", "none", "security_policy"),
  "rulesets.zone_get": op("edge", "Z/rulesets/{ruleset_id}", "Zone WAF Read", "none", "security_policy"),
  "rulesets.account_list": op("edge", "A/rulesets", "Account WAF Read", "cursor", "security_policy"),
  "rulesets.account_get": op("edge", "A/rulesets/{ruleset_id}", "Account WAF Read", "none", "security_policy"),
  "access.apps": op("edge", "A/access/apps", "Access: Apps Read", "page", "security_policy"),
  "access.policies": op("edge", "A/access/policies", "Access: Policies Read", "page", "security_policy"),
  "gateway.rules": op("edge", "A/gateway/rules", "Zero Trust Read", "none", "security_policy"),
  "api_shield.config": op("edge", "Z/api_gateway/configuration", "Domain API Gateway Read", "none", "security_policy"),
  "api_shield.operations": op("edge", "Z/api_gateway/operations", "Domain API Gateway Read", "page", "security_policy"),
} as const satisfies Record<string, Operation>;

const proposed = { status: "gated", gate: "not_registered" } as const;
/**
 * Reads that Session A recorded from the provider's published schema and nobody has reviewed. The real transport refuses
 * them. Discovery asks only after the host has confirmed one by name, which it may do once the registry has it.
 */
export const PROPOSED_OPERATIONS = {
  "workers.subdomain": op("worker", "A/workers/scripts/{script_name}/subdomain", "Workers Metadata Read-Only", "none", "worker", proposed),
  "r2.managed_domain": op("state", "A/r2/buckets/{bucket_name}/domains/managed", "unconfirmed", "none", "r2_bucket", proposed),
  "r2.custom_domains": op("state", "A/r2/buckets/{bucket_name}/domains/custom", "unconfirmed", "none", "domain", proposed),
  "r2.cors": op("state", "A/r2/buckets/{bucket_name}/cors", "unconfirmed", "none", "r2_bucket", proposed),
} as const satisfies Record<string, Operation>;

export type OperationId = keyof typeof OPERATIONS | keyof typeof PROPOSED_OPERATIONS;

export function operation(id: OperationId): Operation {
  return Object.hasOwn(OPERATIONS, id) ? OPERATIONS[id as keyof typeof OPERATIONS] : PROPOSED_OPERATIONS[id as keyof typeof PROPOSED_OPERATIONS];
}
