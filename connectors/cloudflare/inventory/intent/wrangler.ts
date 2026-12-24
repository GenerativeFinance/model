/** Reads wrangler files into declarations. Follows wrangler's own inheritance rules and runs nothing. */
import { sha256 } from "../canonical.ts";
import { InventoryError } from "../errors.ts";
import { bool, isRecord, list, num, rec, str, strings } from "../text.ts";
import type { AttrValue, ResourceKind } from "../types.ts";
import {
  isPlaceholder,
  type BindingDeclaration,
  type ClassMigration,
  type ConfigSource,
  type ConsumerDeclaration,
  type Declaration,
  type DeclaredTarget,
  type Evidence,
  type RouteDeclaration,
} from "./declaration.ts";
import { parseJsonc, type Located } from "./jsonc.ts";
import { parseToml } from "./toml.ts";

/**
 * Keys an environment takes from the top level when it does not set them (wrangler 4.177.0,
 * `normalizeAndValidateEnvironment`). Every binding and `vars` must be repeated, so a missing one is really missing.
 */
const INHERITED = ["name", "main", "compatibility_date", "compatibility_flags", "workers_dev", "route", "routes", "placement", "triggers", "migrations", "observability", "assets"] as const;

type Json = Record<string, unknown>;

export function readWrangler(source: ConfigSource, text: string): readonly Declaration[] {
  const format = source.path.endsWith(".toml") ? "toml" : "jsonc";
  const located = format === "toml" ? parseToml(text) : parseJsonc(text);
  if (!isRecord(located.value)) throw new InventoryError("invalid", "wrangler file is not an object");
  const top = located.value;
  const digest = sha256(text);
  const environments = Object.entries(rec(top, "env"));
  return [declare(source, format, digest, located, top, top, null), ...environments.map(([name, value]) => {
    if (!isRecord(value)) throw new InventoryError("invalid", "wrangler environment is not an object");
    return declare(source, format, digest, located, top, value, name);
  })];
}

function declare(source: ConfigSource, format: "jsonc" | "toml", digest: string, located: Located, top: Json, own: Json, environment: string | null): Declaration {
  const base = environment === null ? "" : `env.${environment}`;
  const at = (path: string, inherited = false): Evidence => {
    const full = inherited || base === "" ? path : path === "" ? base : `${base}.${path}`;
    return { path: source.path, line: located.lines.get(full) ?? located.lines.get(base) ?? 1 };
  };
  const inheritedKeys = new Set<string>();
  const merged: Json = { ...own };
  for (const key of INHERITED) {
    if (environment === null || Object.hasOwn(own, key) || !Object.hasOwn(top, key)) continue;
    // Setting either form replaces the other, so an inherited `routes` must not join a local `route`.
    if ((key === "route" && Object.hasOwn(own, "routes")) || (key === "routes" && Object.hasOwn(own, "route"))) continue;
    merged[key] = top[key];
    inheritedKeys.add(key);
  }
  const baseName = str(merged, "name") ?? "unnamed";
  const pages = str(top, "pages_build_output_dir");
  // `wrangler deploy --env X` appends the environment to an inherited name. An explicit name is used as written.
  // A Pages project holds its preview and production environments under one name.
  const name = pages === null && environment !== null && inheritedKeys.has("name") ? `${baseName}-${environment}` : baseName;
  const placement = rec(merged, "placement");
  const vars = new Map(Object.entries(rec(own, "vars")).map(([key, value]) => [key, { value: typeof value === "string" ? value : null, at: at(`vars.${key}`) }]));
  return {
    source,
    format,
    digest,
    environment,
    kind: pages === null ? "worker" : "pages_project",
    name,
    baseName,
    main: str(merged, "main"),
    attrs: {
      compatibility_date: str(merged, "compatibility_date"),
      compatibility_flags: strings(merged, "compatibility_flags"),
      ...(pages === null
        ? { workers_dev: bool(merged, "workers_dev"), observability: bool(rec(merged, "observability"), "enabled"), has_assets: Object.hasOwn(merged, "assets") || null, placement_mode: str(placement, "mode") }
        : { build_output: pages }),
    },
    vars,
    secrets: strings(rec(own, "secrets"), "required"),
    bindings: bindingsOf(inheritedKeys.has("assets") ? { ...own, assets: merged["assets"] } : own, (path) => at(path, path === "assets" && inheritedKeys.has("assets")), `${source.path}#${environment ?? "default"}`, name),
    routes: routesOf(merged, at, inheritedKeys.has("routes") || inheritedKeys.has("route")),
    consumers: consumersOf(own, at),
    migrations: list(merged, "migrations").filter(isRecord).map(migrationOf),
    crons: strings(rec(merged, "triggers"), "crons"),
    placement: str(placement, "region") ?? str(placement, "hint"),
    provisioning: null,
    at: at(""),
  };
}

interface Simple {
  readonly key: string;
  readonly type: string;
  readonly kind?: ResourceKind;
  /** Field that identifies the target, then the one that names it. */
  readonly id?: string;
  readonly label?: string;
  readonly nameField?: string;
}

const ARRAYS: readonly Simple[] = [
  { key: "d1_databases", type: "d1", kind: "d1_database", id: "database_id", label: "database_name" },
  { key: "r2_buckets", type: "r2_bucket", kind: "r2_bucket", id: "bucket_name" },
  { key: "kv_namespaces", type: "kv_namespace", kind: "kv_namespace", id: "id" },
  { key: "vectorize", type: "vectorize", kind: "ai_service", id: "index_name" },
  { key: "services", type: "service", kind: "worker", id: "service" },
  { key: "workflows", type: "workflow", kind: "workflow", id: "name" },
  { key: "analytics_engine_datasets", type: "analytics_engine" },
  { key: "hyperdrive", type: "hyperdrive" },
  { key: "dispatch_namespaces", type: "dispatch_namespace" },
  { key: "mtls_certificates", type: "mtls_certificate" },
  { key: "pipelines", type: "pipelines" },
  { key: "secrets_store_secrets", type: "secrets_store_secret" },
  { key: "ratelimits", type: "ratelimit", nameField: "name" },
  { key: "send_email", type: "send_email", nameField: "name" },
  { key: "vpc_services", type: "vpc_service" },
];
const SINGLES: readonly (readonly [key: string, type: string])[] = [
  ["ai", "ai"],
  ["browser", "browser"],
  ["images", "images"],
  ["version_metadata", "version_metadata"],
  ["assets", "assets"],
];

function bindingsOf(config: Json, at: (path: string) => Evidence, place: string, worker: string): readonly BindingDeclaration[] {
  const found: BindingDeclaration[] = [];
  for (const rule of ARRAYS) {
    for (const [index, item] of list(config, rule.key).entries()) {
      if (!isRecord(item)) continue;
      const evidence = at(`${rule.key}.${index}`);
      const name = str(item, rule.nameField ?? "binding") ?? "unnamed";
      const target = rule.kind === undefined || rule.id === undefined ? undefined : targetOf(rule, item, `${place}#${name}`);
      const attrs: Record<string, AttrValue> = {};
      if (rule.type === "service") Object.assign(attrs, { service_environment: str(item, "environment"), entrypoint: str(item, "entrypoint") });
      if (rule.type === "workflow") attrs["class_name"] = str(item, "class_name");
      if (rule.type === "r2_bucket") attrs["jurisdiction"] = str(item, "jurisdiction");
      found.push({ type: rule.type, name, attrs, at: evidence, ...(target === undefined ? {} : { target }) });
    }
  }
  for (const [index, item] of list(rec(config, "queues"), "producers").entries()) {
    if (!isRecord(item)) continue;
    const queue = str(item, "queue") ?? "unnamed";
    found.push({ type: "queue", name: str(item, "binding") ?? "unnamed", at: at(`queues.producers.${index}`), target: { kind: "queue", id: queue, label: queue } });
  }
  for (const [index, item] of list(rec(config, "durable_objects"), "bindings").entries()) {
    if (!isRecord(item)) continue;
    const className = str(item, "class_name") ?? "unnamed";
    const script = str(item, "script_name") ?? worker;
    found.push({
      type: "durable_object_namespace",
      name: str(item, "name") ?? "unnamed",
      attrs: { class_name: className },
      at: at(`durable_objects.bindings.${index}`),
      target: { kind: "durable_object_namespace", id: `${script}/${className}`, label: `${script}_${className}`, attrs: { class_name: className } },
    });
  }
  // Passed to the provider as written, so neither their type nor their target is known here.
  for (const [index, item] of list(rec(config, "unsafe"), "bindings").entries()) {
    const name = isRecord(item) ? str(item, "name") : null;
    if (name !== null) found.push({ type: "unsafe", name, at: at(`unsafe.bindings.${index}`) });
  }
  for (const [key, type] of SINGLES) {
    const item = rec(config, key);
    const name = str(item, "binding");
    if (name !== null) found.push({ type, name, at: at(key) });
  }
  return found;
}

function targetOf(rule: Simple, item: Json, place: string): DeclaredTarget | undefined {
  const id = str(item, rule.id as string);
  const label = rule.label === undefined ? null : str(item, rule.label);
  if (id === null && label === null) return undefined;
  const placeholder = id !== null && isPlaceholder(id) ? id : null;
  const attrs: Record<string, AttrValue> = {};
  if (rule.type === "vectorize") attrs["service"] = "vectorize";
  if (rule.type === "workflow") attrs["class_name"] = str(item, "class_name");
  if (rule.type === "r2_bucket") attrs["jurisdiction"] = str(item, "jurisdiction");
  if (rule.type === "d1") attrs["migrations_dir"] = str(item, "migrations_dir");
  if (placeholder !== null || id === null) {
    // The id says nothing. A database name still does within one file and environment; a bare KV id leaves only its place.
    return { kind: rule.kind as ResourceKind, id: `${place}`, label: label ?? `${place.split("#").at(-1)} (no id)`, attrs, ...(placeholder === null ? {} : { placeholder }) };
  }
  return { kind: rule.kind as ResourceKind, id, label: label ?? id, attrs };
}

function routesOf(config: Json, at: (path: string, inherited?: boolean) => Evidence, inherited: boolean): readonly RouteDeclaration[] {
  const single = Object.hasOwn(config, "route");
  const items = single ? [config["route"]] : list(config, "routes");
  return items.flatMap((item, index) => {
    const pattern = typeof item === "string" ? item : isRecord(item) ? str(item, "pattern") : null;
    if (pattern === null) return [];
    const zone = isRecord(item) ? str(item, "zone_name") : null;
    return [{ pattern, zone, customDomain: isRecord(item) && bool(item, "custom_domain") === true, inherited, at: at(single ? "route" : `routes.${index}`, inherited) }];
  });
}

function consumersOf(config: Json, at: (path: string) => Evidence): readonly ConsumerDeclaration[] {
  return list(rec(config, "queues"), "consumers").flatMap((item, index) => {
    const queue = isRecord(item) ? str(item, "queue") : null;
    if (!isRecord(item) || queue === null) return [];
    const wait = num(item, "max_batch_timeout");
    return [{
      queue,
      deadLetter: str(item, "dead_letter_queue"),
      attrs: { type: str(item, "type") === "http_pull" ? "http_pull" : "worker", batch_size: num(item, "max_batch_size"), max_retries: num(item, "max_retries"), max_wait_ms: wait === null ? null : wait * 1000, max_concurrency: num(item, "max_concurrency") },
      at: at(`queues.consumers.${index}`),
    }];
  });
}

function migrationOf(item: Json): ClassMigration {
  const renamed = list(item, "renamed_classes").filter(isRecord);
  return {
    tag: str(item, "tag") ?? "untagged",
    created: [
      ...strings(item, "new_classes").map((name) => ({ name, sqlite: false })),
      ...strings(item, "new_sqlite_classes").map((name) => ({ name, sqlite: true })),
      // Moved in from another Worker, under the name `to` here.
      ...[...renamed, ...list(item, "transferred_classes").filter(isRecord)].flatMap((entry) => (str(entry, "to") === null ? [] : [{ name: str(entry, "to") as string, sqlite: false }])),
    ],
    removed: [...strings(item, "deleted_classes"), ...renamed.flatMap((entry) => str(entry, "from") ?? [])],
  };
}
