/**
 * The connector's own handlers. They answer from the host context and from generic lists, and exist so that the package
 * works end to end. A handler that a peer supplies for the same tool replaces the one here.
 */
import type { Json } from "../contracts/v1/canonical.ts";
import { digest } from "../contracts/v1/canonical.ts";
import type { ResourceBinding } from "../contracts/v1/context.ts";
import { ConnectorError } from "../contracts/v1/errors.ts";
import type { HandlerScope, ToolHandler, ToolHandlers } from "../contracts/v1/ports.ts";
import { KINDS } from "../contracts/v1/tools.ts";
import type { Kind, ToolData } from "../contracts/v1/tools.ts";
import { OPERATIONS } from "../registry/registry.ts";
import { INSPECT, LIST } from "../registry/tuples.ts";

type Data = Record<string, Json>;
const record = (value: Json): Data => {
  if (typeof value !== "object" || value === null || Array.isArray(value)) throw new ConnectorError("provider_schema_changed");
  return value as Data;
};

/** The field that identifies an item of each list, as the provider spells it. */
const ID_FIELD: Readonly<Partial<Record<Kind, string>>> = {
  registration: "domain_name", pages_project: "name", d1_database: "uuid", r2_bucket: "name", queue: "queue_id",
  vectorize_index: "name", workflow: "name", api_operation: "operation_id",
};
const publicResource = ({ ref, kind, label, revision }: ResourceBinding) => ({ ref, kind, label, revision });

const capabilities: ToolHandler<"cf_capabilities"> = async (input, { context, slice }) => {
  const held = new Set(context.capabilities);
  const actions = [...(held.has("R") ? (["read"] as const) : []), ...(held.has("P") ? (["plan"] as const) : [])];
  // Actions that change something are never offered here: each one needs its own approval.
  const profiles = context.resources
    .filter(({ kind, ref, profile, env }) =>
      (input.accountRef ? ref === input.accountRef : kind === "account" || kind === "zone") && profile === input.profile && env === input.env)
    .map(({ ref, env, profile, accountId }) => ({
      alias: profile, env, ref, actions,
      allowedKinds: KINDS.filter((kind) => context.resources.some((r) => r.kind === kind && r.accountId === accountId && r.env === env)),
    }));
  const { items, coverage } = slice(profiles, input.page, digest(profiles as unknown as Json));
  return { data: { profiles: [...items] }, coverage };
};

const verifyIdentity: ToolHandler<"cf_verify_identity"> = async (input, scope) => {
  const account = scope.context.resources.find((r) => r.kind === "account" && r.profile === input.profile && r.env === input.env);
  if (!account) throw new ConnectorError("resource_not_assigned");
  const { value } = await scope.gateway.read("accounts.tokens.verify", { target: account });
  const { status, expires_on: expires } = record(value);
  if (typeof status !== "string") throw new ConnectorError("provider_schema_changed");
  const expiresAt = typeof expires === "string" ? expires.replace(/\.\d+Z$/, "Z") : null;
  // The endpoint does not say what the credential may do, so no scope counts as verified.
  return {
    data: { active: status === "active", expiresAt, verifiedScopes: [], unknownScopes: [...scope.context.capabilities] },
  };
};

const list: ToolHandler<"cf_list"> = async (input, scope) => {
  const [operationId] = LIST[input.kind].operations;
  const target =
    scope.targets[0] ??
    // Without a parent the account must be obvious. Two candidates are an error, never a default.
    (() => {
      const accounts = scope.context.resources.filter((r) => r.kind === "account" && r.profile === input.profile && r.env === input.env);
      if (accounts.length !== 1) throw new ConnectorError("request_malformed");
      return accounts[0]!;
    })();
  const idField = ID_FIELD[input.kind] ?? "id";
  const query = input.kind === "zone" ? { "account.id": target.accountId } : {};
  const { items, coverage } = await scope.gateway.list(operationId!, { target, query }, input.page, (item) => {
    const id = record(item)[idField];
    if (typeof id !== "string") throw new ConnectorError("provider_schema_changed");
    const binding = scope.find(input.kind, id, target);
    return binding ? { key: binding.ref, value: publicResource(binding) } : null;
  });
  // An assigned resource that a full list does not show is either gone or out of the list's sight.
  const blindSpot = OPERATIONS.get(operationId!)?.blindSpot;
  if (blindSpot && coverage.complete && input.page.cursor === undefined) {
    const assigned = scope.context.resources.filter((r) =>
      r.kind === input.kind && r.accountId === target.accountId && r.profile === input.profile && r.env === input.env).length;
    if (items.length < assigned) {
      return { data: { resources: [...items] }, coverage: { ...coverage, complete: false, gaps: [blindSpot] } };
    }
  }
  return { data: { resources: [...items] }, coverage };
};

/** Copy named scalar fields, also from one level down (`config.metric`). Everything else in the answer is dropped. */
const pick = (from: Data, names: Readonly<Record<string, string>>): ToolData<"cf_inspect">["fields"] =>
  Object.entries(names).flatMap(([name, source]): ToolData<"cf_inspect">["fields"] => {
    const [first, second] = source.split(".") as [string, string?];
    const outer = from[first];
    const value = second === undefined ? outer : typeof outer === "object" && outer !== null ? (outer as Data)[second] : undefined;
    if (value === undefined || typeof value === "object") return value === null ? [{ name, value }] : [];
    return [{ name, value: typeof value === "number" && !Number.isSafeInteger(value) ? String(value) : value }];
  });

const SUMMARY: Readonly<Partial<Record<Kind, Readonly<Record<string, string>>>>> = {
  worker: { compatibilityDate: "compatibility_date", usageModel: "usage_model", logpush: "logpush" },
  zone: { status: "status", type: "type", paused: "paused" },
  d1_database: { createdAt: "created_at", fileSize: "file_size", tables: "num_tables", version: "version" },
  queue: { createdAt: "created_on", producers: "producers_total_count", consumers: "consumers_total_count" },
  pages_project: { createdAt: "created_on", productionBranch: "production_branch" },
  r2_bucket: { createdAt: "creation_date", location: "location", storageClass: "storage_class" },
  kv_namespace: { supportsUrlEncoding: "supports_url_encoding" },
  worker_route: { pattern: "pattern" },
  access_app: { type: "type", sessionDuration: "session_duration" },
  access_policy: { decision: "decision" },
  dns_record: { type: "type", proxied: "proxied", ttl: "ttl" },
  // Names of Workers are left out, because the caller may not hold a handle for them. So are the expressions of rules.
  worker_domain: { hostname: "hostname", environment: "environment", enabled: "enabled", previewsEnabled: "previews_enabled" },
  do_namespace: { className: "class", usesSqlite: "use_sqlite" },
  vectorize_index: { createdAt: "created_on", modifiedAt: "modified_on", dimensions: "config.dimensions", metric: "config.metric" },
  ai_gateway: {
    createdAt: "created_at", modifiedAt: "modified_at", authentication: "authentication", collectsLogs: "collect_logs", cacheTtl: "cache_ttl",
    rateLimit: "rate_limiting_limit", rateLimitInterval: "rate_limiting_interval",
  },
  workflow: { className: "class_name", createdAt: "created_on", modifiedAt: "modified_on", triggeredAt: "triggered_on", jurisdiction: "jurisdiction", scriptDeleted: "script_deleted" },
  gateway_rule: { action: "action", enabled: "enabled", precedence: "precedence", modifiedAt: "updated_at" },
  api_operation: { method: "method", endpoint: "endpoint", host: "host", modifiedAt: "last_updated" },
};
const RELATION: Readonly<Record<string, readonly [Kind, string, string]>> = {
  queue: ["queue", "queue_name", "produces_to"],
  kv_namespace: ["kv_namespace", "namespace_id", "uses"],
  r2_bucket: ["r2_bucket", "bucket_name", "uses"],
  d1: ["d1_database", "id", "uses"],
  service: ["worker", "service", "calls"],
};

const inspect: ToolHandler<"cf_inspect"> = async (input, scope) => {
  const [target] = scope.targets;
  const names = target && SUMMARY[target.kind];
  const bindings = target?.kind === "worker" && input.view === "bindings";
  if (!target || !names || !(input.view === "summary" || bindings)) throw new ConnectorError("dependency_missing");
  const [operationId] = INSPECT[target.kind]?.[input.view]?.operations ?? [];
  const { value, revision, gaps } = await (operationId === LIST[target.kind].operations[0]
    ? findInList(scope, operationId!, target)
    : scope.gateway.read(operationId!, { target }));
  const settings = record(value);
  const resource = { ...publicResource(target), revision: target.revision };
  if (!bindings) {
    const fields = pick(settings, names);
    // A field that used to be one value and is a structure now is dropped, and the caller has to know.
    const changed = Object.values(names).some((source) => {
      const value = source.includes(".") ? undefined : settings[source];
      return typeof value === "object" && value !== null;
    });
    return { data: { resource, view: input.view, fields, items: [], edges: [] }, revision, coverage: coverageOf(changed ? [...gaps, "provider_field_changed"] : gaps) };
  }
  if (!Array.isArray(settings["bindings"])) throw new ConnectorError("provider_schema_changed");
  const missing = new Set(gaps);
  const items: ToolData<"cf_inspect">["items"] = [];
  const edges: ToolData<"cf_inspect">["edges"] = [];
  for (const raw of settings["bindings"] as Json[]) {
    const binding = record(raw);
    const { type, name } = binding;
    if (typeof type !== "string" || typeof name !== "string") throw new ConnectorError("provider_schema_changed");
    const relation = Object.hasOwn(RELATION, type) ? RELATION[type] : undefined;
    const native = relation && binding[relation[1]];
    const other = relation && typeof native === "string" ? findByIdOrName(scope, relation[0], native, target) : undefined;
    if (relation && other) edges.push({ from: target.ref, to: other.ref, relation: relation[2] });
    else if (relation) missing.add("binding_target_not_assigned");
    // Values of plain-text variables may be sensitive as well, so only names and types are shown.
    items.push({ ref: other?.ref ?? null, label: name, fields: [{ name: "type", value: type }] });
  }
  if (items.length > 100) throw new ConnectorError("response_too_large");
  return { data: { resource, view: input.view, fields: [], items, edges }, revision, coverage: coverageOf([...missing]) };
};
/** One item out of a list, for kinds without an endpoint of their own. */
async function findInList({ gateway }: HandlerScope, operationId: string, target: ResourceBinding) {
  const idField = ID_FIELD[target.kind] ?? "id";
  const { items, coverage } = await gateway.list(operationId, { target }, { limit: 100 }, (item) =>
    record(item)[idField] === target.nativeId ? { key: target.ref, value: item } : null);
  if (items[0] !== undefined) return { value: items[0], revision: null, gaps: [] };
  // Only a complete list proves that something is absent.
  throw new ConnectorError(coverage.complete && !OPERATIONS.get(operationId)?.blindSpot ? "provider_not_found" : "coverage_incomplete");
}
const coverageOf = (gaps: readonly string[]) => ({ complete: gaps.length === 0, gaps: [...gaps].sort(), nextCursor: null });

/** Queue bindings name a queue, while lists identify it by its identifier. */
function findByIdOrName(scope: HandlerScope, kind: Kind, native: string, near: ResourceBinding): ResourceBinding | undefined {
  const byId = scope.find(kind, native, near);
  if (byId) return byId;
  const named = scope.context.resources.filter(
    (r) => r.kind === kind && r.otherIds?.["name"] === native && r.accountId === near.accountId && r.env === near.env && r.profile === near.profile,
  );
  return named.length === 1 ? named[0] : undefined;
}

export const BUILT_IN: ToolHandlers = Object.freeze({
  cf_capabilities: capabilities,
  cf_verify_identity: verifyIdentity,
  cf_list: list,
  cf_inspect: inspect,
});
