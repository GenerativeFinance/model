// Reads exported plans offline. It runs no tool, follows no hook and keeps no provider ID or raw state: only mapped fields leave it.
import { canonical, digest, looksSecret, Refusal, SECRET_NAME, sha256 } from "./core.ts";
import type { Json, JsonObject } from "./core.ts";
import { lookup } from "./catalogue.ts";

export interface ImportScope {
  /** SHA-256 of the provider IDs this project may touch. The IDs themselves stay in the host. */
  readonly accountDigest: string;
  readonly zoneDigests: readonly string[];
  /** Address in the exported plan to a reference in the inventory. */
  readonly refs: Readonly<Record<string, string>>;
}

export interface ImportedChange {
  readonly ref: string;
  readonly kind: string;
  readonly action: string;
  readonly desired: Json;
  /** What the tool believed the state was. The compiler compares the inventory, not this. */
  readonly toolBefore: Json;
}

export interface Imported {
  readonly source: { readonly kind: "terraform" | "pulumi"; readonly digest: string };
  readonly changes: readonly ImportedChange[];
  readonly unchanged: number;
}

type Mapping = { readonly kind: string; readonly fields: Readonly<Record<string, string>>; readonly fixed?: JsonObject };
const same = (...names: string[]): Record<string, string> => Object.fromEntries(names.map((name) => [name, name]));

const TYPES: Readonly<Record<string, Mapping>> = {
  dns_record: { kind: "dns_record", fields: same("type", "name", "content", "ttl", "proxied") },
  workers_route: { kind: "worker_route", fields: { pattern: "pattern", script: "worker" } },
  d1_database: { kind: "d1_database", fields: { name: "name", jurisdiction: "region" }, fixed: { readReplication: "disabled" } },
  r2_bucket: { kind: "r2_bucket", fields: { name: "name", jurisdiction: "region", storage_class: "storageClass" }, fixed: { publicAccess: false } },
  workers_kv_namespace: { kind: "kv_namespace", fields: { title: "name" } },
  zone_setting: { kind: "zone_setting", fields: { setting_id: "setting", value: "value" } },
};
/** Set by the provider, not by the author. They are dropped, never copied. */
const COMPUTED = new Set(["id", "created_on", "modified_on", "created_at", "creation_date", "comment_modified_on", "tags_modified_on", "proxiable", "meta", "version", "num_tables", "file_size", "uuid", "location", "supports_url_encoding", "editable", "time_remaining"]);
/** Allowed only when empty. A value would be a setting that this connector cannot carry over. */
const MUST_BE_EMPTY = new Set(["comment", "tags", "settings", "data", "priority", "read_replication", "primary_location_hint"]);

const object = (value: unknown, what: string): Record<string, unknown> => {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new Refusal("import_invalid", `${what} is not an object`);
  return value as Record<string, unknown>;
};
const isEmpty = (value: unknown): boolean =>
  value === null || value === undefined || (typeof value === "object" && Object.values(value).every(isEmpty));

function onlyKeys(value: Record<string, unknown>, allowed: readonly string[], what: string, code = "import_not_sanitized"): void {
  if (Object.keys(value).some((key) => !allowed.includes(key))) throw new Refusal(code, `${what} carries sections that were not removed`);
}

function marked(sensitive: unknown): boolean {
  return sensitive === true || (sensitive !== null && typeof sensitive === "object" && Object.values(sensitive).some(marked));
}

/** Terraform marks what it does not know yet with `true`, and writes a known list or object as an empty one. Any other mark counts as unknown. */
function isKnown(mark: unknown): boolean {
  return mark === false || (mark !== null && typeof mark === "object" && Object.values(mark).every(isKnown));
}

function project(type: string, state: unknown, unknown: unknown, scope: ImportScope): JsonObject | null {
  if (state === null || state === undefined) return null;
  const mapping = TYPES[type];
  if (mapping === undefined) throw new Refusal("import_type_unsupported", "a resource type has no mapping");
  const found: Record<string, Json> = { ...mapping.fixed };
  for (const [key, value] of Object.entries(object(state, "a resource state"))) {
    if (key === "account_id") {
      if (sha256(String(value)) !== scope.accountDigest) throw new Refusal("wrong_account", "the exported plan targets another account");
    } else if (key === "zone_id") {
      if (!scope.zoneDigests.includes(sha256(String(value)))) throw new Refusal("wrong_zone", "the exported plan targets another zone");
    } else if (Object.hasOwn(mapping.fields, key)) {
      if (typeof value === "string" && looksSecret(value)) throw new Refusal("secret_in_input", "a mapped field looks like a credential");
      if (value !== null) found[mapping.fields[key]!] = value as Json;
    } else if (!COMPUTED.has(key) && !(MUST_BE_EMPTY.has(key) && isEmpty(value))) {
      throw new Refusal("import_field_unsupported", "a resource sets a field that has no mapping");
    }
  }
  for (const [key, value] of Object.entries(isEmpty(unknown) ? {} : object(unknown, "unknown values"))) {
    if (!isKnown(value) && !COMPUTED.has(key)) throw new Refusal("import_value_unknown", "a planned value is known only after the change");
  }
  return found;
}

function finish(kind: "terraform" | "pulumi", changes: ImportedChange[], unchanged: number): Imported {
  if (new Set(changes.map((change) => change.ref)).size !== changes.length) throw new Refusal("duplicate_target", "two addresses name one resource");
  const ordered = changes.sort((a, b) => (a.ref < b.ref ? -1 : 1));
  // The digest covers only what was carried over, so a secret in the rest cannot be tested against it.
  return { source: { kind, digest: digest(ordered) }, changes: ordered, unchanged };
}

function change(address: unknown, type: string, action: string, before: JsonObject | null, after: JsonObject | null, scope: ImportScope): ImportedChange {
  const ref = typeof address === "string" && Object.hasOwn(scope.refs, address) ? scope.refs[address]! : null;
  if (ref === null) throw new Refusal("import_target_unknown", "an address has no reference in the inventory");
  const kind = TYPES[type]!.kind;
  lookup(kind, action);
  if ((action === "create") !== (before === null) || (action === "retire") !== (after === null)) {
    throw new Refusal("import_invalid", "the exported before and after states do not match the action");
  }
  const updateFields = kind === "d1_database" ? ["readReplication"] : kind === "r2_bucket" ? ["storageClass"] : null;
  const desired = action === "retire" ? null : action === "update" && updateFields !== null && after !== null
    ? Object.fromEntries(updateFields.map((key) => [key, after[key] ?? null]))
    : after;
  if (action === "update" && updateFields !== null && before !== null && after !== null) {
    const outside = Object.keys({ ...before, ...after }).filter((key) => !updateFields.includes(key) && canonical(after[key] ?? null) !== canonical(before[key] ?? null));
    if (outside.length > 0) throw new Refusal("hidden_replacement", "this field cannot change without a new resource");
  }
  return { ref, kind, action, desired, toolBefore: before };
}

/** `terraform show -json plan` reduced to `{format_version, terraform_version, complete, errored, resource_changes}`. */
export function importTerraform(input: unknown, scope: ImportScope): Imported {
  const plan = object(input, "the plan");
  onlyKeys(plan, ["format_version", "terraform_version", "complete", "errored", "applyable", "timestamp", "resource_changes", "resource_drift"], "the plan");
  if (!/^1\.\d+$/.test(String(plan["format_version"]))) throw new Refusal("import_version_unsupported", "only plan format 1.x is read");
  if (plan["errored"] === true || plan["complete"] === false) throw new Refusal("import_incomplete", "the tool did not finish this plan");
  if (!isEmpty(plan["resource_drift"])) throw new Refusal("remote_changed", "the tool saw drift");
  if (!Array.isArray(plan["resource_changes"])) throw new Refusal("import_invalid", "no list of changes");
  let unchanged = 0;
  const changes: ImportedChange[] = [];
  for (const raw of plan["resource_changes"]) {
    const item = object(raw, "a change");
    const inner = object(item["change"], "a change");
    const actions = Array.isArray(inner["actions"]) ? inner["actions"].join("+") : "";
    if (item["mode"] !== undefined && item["mode"] !== "managed") continue;
    if (actions === "no-op" || actions === "read") {
      unchanged++;
      continue;
    }
    if (actions === "delete+create" || actions === "create+delete" || !isEmpty(inner["replace_paths"])) throw new Refusal("hidden_replacement", "a change replaces its resource");
    const action = ({ create: "create", update: "update", delete: "retire" } as Record<string, string>)[actions];
    if (action === undefined) throw new Refusal("unsupported_action", "the tool plans an action with no counterpart here");
    if (marked(inner["before_sensitive"]) || marked(inner["after_sensitive"])) throw new Refusal("import_not_sanitized", "a change carries values marked sensitive");
    if (!isEmpty(inner["importing"]) || item["previous_address"] !== undefined || item["deposed"] !== undefined) throw new Refusal("unsupported_action", "moves and imports are not carried over");
    const type = /^cloudflare_([a-z0-9_]+)$/.exec(String(item["type"]))?.[1] ?? "";
    const provider = String(item["provider_name"]);
    if (provider !== "registry.terraform.io/cloudflare/cloudflare") throw new Refusal("import_type_unsupported", "another provider");
    changes.push(change(item["address"], type, action, project(type, inner["before"], null, scope), project(type, inner["after"], inner["after_unknown"], scope), scope));
  }
  return finish("terraform", changes, unchanged);
}

const PULUMI_SECRET = "4dabf18193072939515e22adb298388d";
const PULUMI_TYPES: Readonly<Record<string, string>> = {
  "cloudflare:index/dnsRecord:DnsRecord": "dns_record",
  "cloudflare:index/workersRoute:WorkersRoute": "workers_route",
  "cloudflare:index/d1Database:D1Database": "d1_database",
  "cloudflare:index/r2Bucket:R2Bucket": "r2_bucket",
  "cloudflare:index/workersKvNamespace:WorkersKvNamespace": "workers_kv_namespace",
  "cloudflare:index/zoneSetting:ZoneSetting": "zone_setting",
};

/** `pulumi preview --json` reduced to `{steps}` with `{op, urn, oldState, newState}` and only `{type, inputs}` in each state. */
export function importPulumi(input: unknown, scope: ImportScope): Imported {
  const preview = object(input, "the preview");
  onlyKeys(preview, ["steps", "changeSummary", "duration"], "the preview");
  if (!Array.isArray(preview["steps"])) throw new Refusal("import_invalid", "no list of steps");
  if (canonicalHas(preview, PULUMI_SECRET)) throw new Refusal("secret_in_input", "the preview contains a wrapped secret");
  let unchanged = 0;
  const changes: ImportedChange[] = [];
  for (const raw of preview["steps"]) {
    const step = object(raw, "a step");
    onlyKeys(step, ["op", "urn", "oldState", "newState", "diffReasons", "replaceReasons", "detailedDiff", "provider"], "a step");
    const op = String(step["op"]);
    const [old, next] = [step["oldState"], step["newState"]].map((state) => {
      if (state === undefined || state === null) return null;
      const found = object(state, "a state");
      onlyKeys(found, ["type", "inputs"], "a state");
      return found;
    });
    const type = String((next ?? old)?.["type"]);
    if (op === "same" || op === "read" || op === "refresh" || type === "pulumi:pulumi:Stack" || type === "pulumi:providers:cloudflare") {
      unchanged++;
      continue;
    }
    if (op.includes("replace") || !isEmpty(step["replaceReasons"])) throw new Refusal("hidden_replacement", "a step replaces its resource");
    const action = ({ create: "create", update: "update", delete: "retire" } as Record<string, string>)[op];
    if (action === undefined) throw new Refusal("unsupported_action", "the tool plans an action with no counterpart here");
    const mapped = PULUMI_TYPES[type];
    if (mapped === undefined) throw new Refusal("import_type_unsupported", "a resource type has no mapping");
    if (old != null && next != null && old["type"] !== next["type"]) throw new Refusal("import_invalid", "the resource type changed between states");
    const inputs = (state: Record<string, unknown> | null | undefined): JsonObject | null => {
      if (state === null || state === undefined) return null;
      const values = Object.entries(object(state["inputs"], "inputs")).filter(([key]) => key !== "__defaults");
      if (values.some(([, value]) => typeof value === "string" && /^04da6b54-80e4-46f7-96ec-b56ff0331ba9$/.test(value))) throw new Refusal("import_value_unknown", "a planned value is known only after the change");
      return project(mapped, Object.fromEntries(values.map(([key, value]) => [key.replace(/[A-Z]/g, (letter) => `_${letter.toLowerCase()}`), value])), null, scope);
    };
    changes.push(change(step["urn"], mapped, action, inputs(old), inputs(next), scope));
  }
  return finish("pulumi", changes, unchanged);
}

function canonicalHas(value: unknown, key: string): boolean {
  if (value === null || typeof value !== "object") return false;
  return Object.hasOwn(value, key) || Object.values(value).some((item) => canonicalHas(item, key));
}

// Wrangler configuration

/** Removes comments and trailing commas outside strings. Everything else stays as it is, so JSON.parse still judges it. */
export function parseJsonc(source: string): unknown {
  const parts = source.match(/"(?:\\[^]|[^"\\])*"|\/\/[^\n]*|\/\*[^]*?\*\/|[^]/g) ?? [];
  const bare = parts.filter((part) => !part.startsWith("//") && !part.startsWith("/*"));
  const kept = bare.filter((part, index) => {
    if (part !== ",") return true;
    const next = bare.slice(index + 1).find((item) => item.trim() !== "");
    return next !== "}" && next !== "]";
  });
  try {
    return JSON.parse(kept.join(""));
  } catch {
    throw new Refusal("config_invalid", "the configuration is not JSON with comments");
  }
}

export interface WorkerConfig {
  readonly worker: string;
  readonly bindings: readonly { readonly name: string; readonly type: string; readonly target: string }[];
  /** `id` is null when the configuration leaves it to Wrangler. */
  readonly databases: readonly { readonly binding: string; readonly name: string; readonly id: string | null }[];
  /** How many queues this Worker reads from, by its configuration. An upload does not carry that. */
  readonly consumers: number;
  readonly routes: readonly string[];
  readonly lifecycleDigest: string | null;
  readonly varNames: readonly string[];
}

const HARMLESS = new Set(["$schema", "name", "main", "compatibility_date", "compatibility_flags", "observability", "workers_dev", "preview_urls", "env", "vars", "routes", "route", "minify", "upload_source_maps", "migrations", "placement", "limits", "rules", "logpush", "assets", "no_bundle", "find_additional_modules"]);
const FAMILIES: Readonly<Record<string, readonly [type: string, target: string]>> = {
  d1_databases: ["d1_database", "database_name"],
  r2_buckets: ["r2_bucket", "bucket_name"],
  kv_namespaces: ["kv_namespace", "id"],
  vectorize: ["vectorize", "index_name"],
  services: ["service", "service"],
};

/** Every field of a binding that this reader takes in, or that has no effect on a deployed Worker. Any other one is refused. */
const FIELDS: Readonly<Record<string, readonly string[]>> = {
  d1_databases: ["binding", "database_name", "database_id", "migrations_dir", "migrations_table", "preview_database_id"],
  r2_buckets: ["binding", "bucket_name", "preview_bucket_name"],
  kv_namespaces: ["binding", "id", "preview_id"],
  vectorize: ["binding", "index_name"],
  services: ["binding", "service", "environment"],
  producers: ["binding", "queue"],
  durable_objects: ["name", "class_name"], // With `script_name` the class would belong to another Worker.
};
function fields(raw: unknown, family: string): Record<string, unknown> {
  const item = object(raw, "a binding");
  if (Object.keys(item).some((key) => !FIELDS[family]!.includes(key))) throw new Refusal("config_unsupported", "a binding has a setting that this reader does not know");
  return item;
}

/** The Worker that `wrangler deploy --env <target>` would send. Bindings and variables are not inherited by an environment. */
export function readWranglerConfig(source: string, target: string | null): WorkerConfig {
  const root = object(parseJsonc(source), "the configuration");
  const environments = root["env"] === undefined ? {} : object(root["env"], "env");
  if (target !== null && !Object.hasOwn(environments, target)) throw new Refusal("environment_missing", "the configuration has no such environment");
  const own = target === null ? root : object(environments[target], "the environment");
  for (const section of [root, own]) {
    const unknown = Object.keys(section).filter((key) => !HARMLESS.has(key) && !Object.hasOwn(FAMILIES, key) && key !== "queues" && key !== "durable_objects");
    if (unknown.length > 0) throw new Refusal("config_unsupported", `${unknown.length} setting(s) that this reader does not know`);
  }
  const base = String(root["name"] ?? "");
  const worker = target === null ? base : typeof own["name"] === "string" ? own["name"] : `${base}-${target}`;
  const bindings: { name: string; type: string; target: string }[] = [];
  const add = (name: unknown, type: string, value: unknown): void => {
    if (typeof name !== "string" || typeof value !== "string" || value === "") throw new Refusal("binding_incomplete", "a binding names no resource");
    bindings.push({ name, type, target: value });
  };
  for (const [family, [type, field]] of Object.entries(FAMILIES)) {
    for (const raw of (own[family] ?? []) as unknown[]) {
      const item = fields(raw, family);
      if (Object.values(item).some((value) => typeof value === "string" && value.startsWith("REPLACE_WITH_"))) throw new Refusal("binding_placeholder", "a binding still holds a placeholder instead of an ID");
      const scoped = family === "services" && typeof item["environment"] === "string" ? `${String(item[field])}-${item["environment"]}` : item[field];
      add(item["binding"], type, scoped);
    }
  }
  const queues = own["queues"] === undefined ? {} : object(own["queues"], "queues");
  onlyKeys(queues, ["producers", "consumers"], "queues", "config_unsupported");
  for (const item of ((queues["producers"] ?? []) as unknown[]).map((raw) => fields(raw, "producers"))) add(item["binding"], "queue", item["queue"]);
  const objects = own["durable_objects"] === undefined ? {} : object(own["durable_objects"], "durable_objects");
  onlyKeys(objects, ["bindings"], "durable_objects", "config_unsupported");
  for (const item of ((objects["bindings"] ?? []) as unknown[]).map((raw) => fields(raw, "durable_objects"))) add(item["name"], "durable_object", item["class_name"]);
  const vars = own["vars"] === undefined ? {} : object(own["vars"], "vars");
  // The whole file is checked, because a secret in another section of it is exposed all the same.
  const sections = [root, ...Object.values(environments).map((item) => object(item, "an environment"))];
  for (const [key, value] of sections.flatMap((section) => (section["vars"] === undefined ? [] : Object.entries(object(section["vars"], "vars"))))) {
    if (typeof value === "string" && value !== "" && (SECRET_NAME.test(key) || looksSecret(value))) throw new Refusal("secret_in_input", "a plain variable looks like a secret");
  }
  if (new Set(bindings.map((item) => item.name)).size !== bindings.length) throw new Refusal("binding_duplicate", "two bindings share a name");
  // `migrations` is inherited by an environment that does not set its own.
  const lifecycle = own["migrations"] ?? root["migrations"];
  const routes = (own["routes"] ?? (own["route"] === undefined ? (target === null ? [] : (root["routes"] ?? [])) : [own["route"]])) as unknown[];
  return {
    worker,
    bindings: bindings.sort((a, b) => (a.name < b.name ? -1 : 1)),
    databases: ((own["d1_databases"] ?? []) as Record<string, unknown>[]).map((item) => ({ binding: String(item["binding"]), name: String(item["database_name"]), id: typeof item["database_id"] === "string" ? item["database_id"] : null })),
    consumers: ((queues["consumers"] ?? []) as unknown[]).length,
    routes: routes.map((item) => (typeof item === "string" ? item : String(object(item, "a route")["pattern"]))),
    lifecycleDigest: isEmpty(lifecycle) ? null : digest(lifecycle),
    varNames: Object.keys(vars).sort(),
  };
}
