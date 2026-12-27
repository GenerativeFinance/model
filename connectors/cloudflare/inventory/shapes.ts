/**
 * Types of the provider fields discovery reads. The readers in `text.ts` turn a wrong type into an absent value, which
 * would look like a setting that was switched off. A record that breaks its shape is therefore reported as malformed.
 */
import type { OperationId } from "./operations.ts";
import { isRecord } from "./text.ts";

type Type = "string" | "number" | "boolean" | "object" | "array";
type Shape = Partial<Record<Type, string>>;

/** Field names by type, separated by spaces. A dot goes into an object. */
const SHAPES: Partial<Record<OperationId, Shape>> = {
  "accounts.get": { string: "id type", boolean: "settings.enforce_twofactor" },
  "zones.get": { string: "id name status type plan.legacy_id account.id", boolean: "paused" },
  "registrar.list": { string: "id name domain_name status expires_at", boolean: "auto_renew locked" },
  "workers.list": {
    string: "id tag compatibility_date migration_tag placement_mode placement.mode placement.region usage_model modified_on",
    boolean: "has_assets logpush observability.enabled",
    array: "compatibility_flags handlers",
  },
  "workers.settings": {
    string: "name type class_name entrypoint environment jurisdiction database_id id namespace_id bucket_name queue_name service index_name workflow_name",
  },
  "workers.versions": { string: "id metadata.source metadata.created_on", number: "number", boolean: "metadata.hasPreview metadata.has_preview", object: "metadata annotations metadata.annotations" },
  "workers.deployments": { string: "id source strategy created_on", array: "versions" },
  "workers.domains": { string: "id hostname service zone_id", boolean: "enabled" },
  "workers.routes": { string: "id pattern script" },
  "builds.list": { string: "id build_uuid build_outcome status created_on build_trigger_metadata.commit_hash build_trigger_metadata.branch" },
  "pages.projects": {
    string: "name production_branch build_config.root_dir build_config.destination_dir subdomain source.type canonical_deployment.id",
    boolean: "uses_functions",
    array: "domains",
  },
  "pages.deployments": {
    string: "id environment latest_stage.name latest_stage.status deployment_trigger.metadata.branch deployment_trigger.metadata.commit_hash created_on",
    boolean: "is_skipped",
  },
  "d1.list": { string: "uuid name version jurisdiction read_replication.mode", number: "file_size num_tables" },
  "r2.list": { string: "name jurisdiction location storage_class" },
  "kv.list": { string: "id title jurisdiction", boolean: "supports_url_encoding" },
  "workers.subdomain": { boolean: "enabled previews_enabled" },
  "r2.managed_domain": { boolean: "enabled" },
  "r2.custom_domains": { string: "domain zoneId minTLS", boolean: "enabled" },
  "r2.cors": { array: "rules" },
  "queues.list": {
    string: "queue_id queue_name jurisdiction",
    number: "settings.delivery_delay settings.message_retention_period producers_total_count consumers_total_count",
    boolean: "settings.delivery_paused",
  },
  "queues.consumers": {
    string: "consumer_id type script script_name dead_letter_queue",
    number: "settings.batch_size settings.max_concurrency settings.max_retries settings.max_wait_time_ms settings.retry_delay settings.visibility_timeout_ms",
  },
  "durable_objects.list": { string: "id name class script", boolean: "use_sqlite" },
  "vectorize.list": { string: "name config.metric config.preset", number: "config.dimensions" },
  "ai.models": { string: "name task.name" },
  "ai_gateway.list": { string: "id", boolean: "collect_logs authentication", number: "cache_ttl rate_limiting_limit" },
  "workflows.list": { string: "id name class_name script_name jurisdiction", boolean: "script_deleted", object: "instances" },
  "containers.list": {
    string: "id name image configuration.image instance_type configuration.instance_type jurisdiction constraints.jurisdiction durable_objects.namespace_id",
    number: "max_instances instances",
    array: "regions constraints.regions",
  },
  "dns.list": { string: "id name type content", boolean: "proxied", number: "ttl" },
  "rulesets.zone_list": { string: "id phase kind version" },
  "rulesets.account_list": { string: "id phase kind version" },
  "rulesets.zone_get": { string: "version", array: "rules" },
  "rulesets.account_get": { string: "version", array: "rules" },
  "access.apps": { string: "id type domain session_duration", array: "policies self_hosted_domains destinations" },
  "access.policies": { string: "id decision session_duration", array: "include exclude require" },
  "gateway.rules": { string: "id action traffic identity device_posture", boolean: "enabled", number: "precedence" },
  "api_shield.config": { array: "auth_id_characteristics" },
  "api_shield.operations": { string: "operation_id method endpoint" },
};

const CHECKS = new Map<string, readonly (readonly [path: readonly string[], type: Type])[]>(
  Object.entries(SHAPES).map(([id, shape]) => [id, Object.entries(shape).flatMap(([type, names]) => names.split(" ").map((name) => [name.split("."), type as Type] as const))]),
);

/** False when a field is present with the wrong type. An absent field or null is a valid "not set". */
export function hasShape(id: OperationId, item: Record<string, unknown>): boolean {
  return (CHECKS.get(id) ?? []).every(([path, type]) => {
    let value: unknown = item;
    for (const name of path) {
      if (!isRecord(value)) return false;
      value = Object.hasOwn(value, name) ? value[name] : undefined;
      if (value === undefined || value === null) return true;
    }
    return type === "array" ? Array.isArray(value) : type === "object" ? isRecord(value) : typeof value === type;
  });
}

const MAX_NESTING = 64;

/** Provider JSON this deep is not a real answer, and walking it would exhaust the stack. */
export function tooDeep(value: unknown, depth = 0): boolean {
  if (typeof value !== "object" || value === null || ArrayBuffer.isView(value)) return false;
  if (depth >= MAX_NESTING) return true;
  for (const item of Array.isArray(value) ? value : Object.values(value)) if (tooDeep(item, depth + 1)) return true;
  return false;
}
