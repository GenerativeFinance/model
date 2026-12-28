import type { ResourceKind } from "./types.ts";

interface AttributeList {
  readonly attrs: readonly string[];
  readonly facts: readonly string[];
}

/**
 * Closed list of what a node of each kind may carry. The builder refuses anything else, so a new provider field
 * cannot reach an agent before someone adds it here on purpose.
 */
export const ATTRIBUTES: Readonly<Record<ResourceKind, AttributeList>> = {
  account: { attrs: ["type", "enforce_two_factor"], facts: [] },
  zone: { attrs: ["status", "type", "paused", "plan", "tls_settings", "hsts"], facts: [] },
  domain: { attrs: ["hostname", "enabled", "source", "registrar_status", "auto_renew", "locked", "min_tls"], facts: ["expires_at"] },
  dns_record: {
    attrs: ["type", "proxied", "ttl", "content_class", "content_digest", "delegation"],
    facts: [],
  },
  worker: {
    attrs: [
      "compatibility_date",
      "compatibility_flags",
      "handlers",
      "placement_mode",
      "workers_dev",
      "preview_urls",
      "logpush",
      "usage_model",
      "migration_tag",
      "role",
      "main",
      "region_claim",
      "crons",
      "observability",
      "has_assets",
      "source_match",
      "source_digest",
    ],
    facts: ["modified_on"],
  },
  pages_project: {
    attrs: ["production_branch", "build_root", "build_output", "uses_functions", "subdomain", "source_type", "role", "compatibility_date", "compatibility_flags"],
    facts: [],
  },
  deployment: {
    attrs: ["environment", "strategy", "source", "stage", "status", "branch", "commit", "split", "skipped"],
    facts: ["created_on"],
  },
  version: { attrs: ["number", "source", "commit", "has_preview"], facts: ["created_on"] },
  build: { attrs: ["status", "outcome", "branch", "commit"], facts: ["created_on"] },
  route: { attrs: ["pattern", "zone_name", "disabled"], facts: [] },
  binding: {
    attrs: ["type", "name", "class_name", "entrypoint", "service_environment", "jurisdiction", "environment", "placeholder", "declared_target", "secret"],
    facts: [],
  },
  d1_database: {
    attrs: ["jurisdiction", "engine_version", "read_replication", "schema_digest", "schema_objects", "migration_status", "migrations_applied", "migrations_pending", "migrations_dir", "placeholder"],
    facts: ["file_size", "num_tables"],
  },
  r2_bucket: {
    attrs: ["jurisdiction", "location", "storage_class", "placeholder", "public_address", "public_domains", "cors"],
    facts: ["objects_seen", "bytes_seen", "prefixes_read", "objects_complete", "objects_oldest", "objects_newest", "objects_undated", "storage_classes"],
  },
  kv_namespace: { attrs: ["jurisdiction", "url_encoding", "placeholder"], facts: ["keys_seen", "keys_complete", "key_groups"] },
  queue: { attrs: ["jurisdiction", "delivery_delay", "retention_seconds", "delivery_paused"], facts: ["producers_total", "consumers_total"] },
  queue_consumer: {
    attrs: ["type", "batch_size", "max_retries", "max_wait_ms", "max_concurrency", "retry_delay", "visibility_timeout_ms", "dead_letter"],
    facts: [],
  },
  durable_object_namespace: { attrs: ["class_name", "sqlite", "migration_tag"], facts: [] },
  security_policy: {
    attrs: [
      "policy_type",
      "phase",
      "ruleset_kind",
      "version",
      "rules",
      "actions",
      "effects",
      "scopes",
      "rule_digest",
      "decision",
      "app_type",
      "session_duration",
      "precedence",
      "enabled",
      "selectors",
      "policies",
      "effective",
      "method",
      "endpoint",
      "auth_characteristics",
      "features",
    ],
    facts: [],
  },
  ai_service: {
    attrs: ["service", "model", "task", "dimensions", "metric", "logs_collected", "authentication", "cache_ttl", "rate_limit", "availability", "placeholder"],
    facts: ["vector_count"],
  },
  workflow: { attrs: ["class_name", "script_deleted", "jurisdiction"], facts: ["instances"] },
  container: {
    attrs: ["image_repository", "image_digest", "instance_type", "max_instances", "regions", "jurisdiction", "class_name", "endpoint", "runtime"],
    facts: ["active_instances"],
  },
  placement: { attrs: ["type", "value"], facts: [] },
  config: {
    attrs: ["path", "environment", "format", "role", "digest", "deploy_target", "provisioning_state", "accounts"],
    facts: [],
  },
};
