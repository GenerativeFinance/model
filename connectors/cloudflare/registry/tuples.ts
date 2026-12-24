/**
 * Which operations one tool call may use. A combination that is missing here is refused before anything else happens,
 * so a caller can never reach a provider endpoint by naming it.
 */
import type { Kind, Privilege, ToolCall, View } from "../contracts/v1/tools.ts";

export interface Tuple {
  readonly privilege: Privilege;
  readonly operations: readonly string[];
}
const local = (privilege: Privilege): Tuple => ({ privilege, operations: [] });
const reads = (...operations: string[]): Tuple => ({ privilege: "R", operations });
const sensitive = (...operations: string[]): Tuple => ({ privilege: "S", operations });

export const LIST: Readonly<Record<Kind, Tuple>> = {
  account: reads("accounts.list"),
  zone: reads("zones.list"),
  registration: reads("registrar.registrations.list"),
  worker: reads("workers.scripts.list"),
  worker_domain: reads("workers.domains.list"),
  worker_route: reads("workers.routes.list"),
  pages_project: reads("pages.projects.list"),
  d1_database: reads("d1.databases.list"),
  r2_bucket: reads("r2.buckets.list"),
  kv_namespace: reads("kv.namespaces.list"),
  queue: reads("queues.list"),
  do_namespace: reads("durable_objects.namespaces.list"),
  vectorize_index: reads("vectorize.indexes.list"),
  ai_model: reads("ai.models.list"),
  ai_gateway: reads("ai_gateway.gateways.list"),
  workflow: reads("workflows.list"),
  container: reads("containers.applications.list"),
  dns_record: reads("dns.records.list"),
  zone_ruleset: reads("zones.rulesets.list"),
  account_ruleset: reads("accounts.rulesets.list"),
  access_app: reads("access.apps.list"),
  access_policy: reads("access.policies.list"),
  gateway_rule: reads("gateway.rules.list"),
  api_operation: reads("api_gateway.operations.list"),
};
/** These live in a zone, so listing them needs a zone as `parentRef`. */
export const ZONE_KINDS: ReadonlySet<Kind> = new Set(["worker_route", "dns_record", "zone_ruleset", "api_operation"]);

export const INSPECT: Readonly<Partial<Record<Kind, Partial<Record<View, Tuple>>>>> = {
  account: { summary: reads("accounts.get"), policies: reads("accounts.rulesets.list", "access.policies.list", "gateway.rules.list") },
  zone: {
    summary: reads("zones.get"),
    config: reads("zones.settings.get", "api_gateway.configuration.get"),
    routes: reads("workers.routes.list"),
    policies: reads("zones.rulesets.list", "zones.rulesets.entrypoint"),
  },
  worker: {
    summary: reads("workers.settings.get"),
    config: reads("workers.settings.get"),
    bindings: reads("workers.settings.get"),
    routes: reads("workers.domains.list", "workers.routes.list"),
    versions: reads("workers.versions.list"),
    builds: reads("workers.builds.list"),
    deployments: reads("workers.deployments.list", "workers.deployments.get"),
  },
  pages_project: { deployments: reads("pages.deployments.list", "pages.deployments.get") },
  d1_database: {
    summary: reads("d1.databases.get"),
    schema: sensitive("d1.query.read"),
    migrations: sensitive("d1.query.read"),
  },
  r2_bucket: { summary: reads("r2.buckets.get"), objects: sensitive("r2.objects.list") },
  kv_namespace: { keys: sensitive("kv.keys.list") },
  queue: { summary: reads("queues.get"), config: reads("queues.get", "queues.consumers.list") },
  dns_record: { summary: reads("dns.records.get") },
  zone_ruleset: { summary: reads("zones.rulesets.get"), policies: reads("zones.rulesets.get") },
  account_ruleset: { summary: reads("accounts.rulesets.get"), policies: reads("accounts.rulesets.get") },
};

type MetricCall = Extract<ToolCall, { tool: "cf_metrics" }>["input"]["metric"];
/** `dbErrors` has no documented dataset, and `status` counts Worker outcomes. */
const METRICS: Readonly<Partial<Record<MetricCall, { readonly kinds: readonly Kind[]; readonly tuple: Tuple }>>> = {
  requests: { kinds: ["worker"], tuple: reads("graphql.workers.invocations") },
  cpu: { kinds: ["worker"], tuple: reads("graphql.workers.invocations") },
  errors: { kinds: ["worker"], tuple: reads("graphql.workers.invocations") },
  status: { kinds: ["worker"], tuple: reads("graphql.workers.invocations") },
  usage: { kinds: ["d1_database"], tuple: reads("graphql.d1.analytics") },
  queueDepth: { kinds: ["queue"], tuple: reads("queues.metrics.get") },
  security: { kinds: ["zone"], tuple: sensitive("graphql.zones.firewall_events") },
};
const EVENTS: Readonly<Record<string, Partial<Record<Kind, Tuple>>>> = {
  log: { worker: sensitive("workers.telemetry.query") },
  trace: { worker: sensitive("workers.telemetry.query") },
  audit: { account: sensitive("accounts.audit.list") },
  security: { zone: sensitive("graphql.zones.firewall_events") },
  deployment: { worker: sensitive("workers.deployments.list"), pages_project: sensitive("pages.deployments.list") },
};
const HEALTH: Readonly<Partial<Record<Kind, Tuple>>> = {
  worker: reads("graphql.workers.invocations", "workers.deployments.list"),
  queue: reads("queues.metrics.get"),
  d1_database: reads("graphql.d1.analytics"),
};

/** `cf_apply` never deploys or rolls back: `workers.versions.create` and `workers.deployments.create` are left out. */
export const APPLY_OPERATIONS = [
  "workers.settings.edit", "workers.secrets.put", "workers.routes.create", "workers.routes.update", "workers.domains.put",
  "d1.databases.create", "d1.databases.edit", "d1.query.write", "r2.buckets.create", "r2.buckets.edit",
  "kv.namespaces.create", "kv.namespaces.update", "queues.create", "queues.edit", "queues.consumers.create",
  "dns.records.create", "dns.records.edit", "zones.settings.edit", "zones.rulesets.update", "accounts.rulesets.update",
  "access.apps.update", "access.policies.update",
  "dns.records.delete", "workers.routes.delete", "workers.scripts.delete", "d1.databases.delete", "r2.buckets.delete",
  "kv.namespaces.delete", "queues.delete",
] as const;

/** Refs named by a call, in the order in which they appear. */
export function refsOf(call: ToolCall): readonly string[] {
  switch (call.tool) {
    case "cf_capabilities":
    case "cf_cost":
      return call.input.accountRef ? [call.input.accountRef] : [];
    case "cf_list":
      return call.input.parentRef ? [call.input.parentRef] : [];
    case "cf_metrics":
      return call.input.refs;
    case "cf_plan":
      return [call.input.action === "create" ? call.input.parentRef : call.input.ref];
    case "cf_inspect":
    case "cf_worker_source":
    case "cf_events":
    case "cf_health":
      return [call.input.ref];
    default:
      return [];
  }
}

/** Null means that the combination does not exist. `kinds` are the kinds of `refsOf(call)`. */
export function tupleOf(call: ToolCall, kinds: readonly Kind[]): Tuple | null {
  const [kind] = kinds;
  switch (call.tool) {
    case "cf_verify_identity":
      return sensitive("accounts.tokens.verify", "user.tokens.verify");
    case "cf_capabilities":
      return kind === undefined || kind === "account" ? local("R") : null;
    case "cf_list":
      if (ZONE_KINDS.has(call.input.kind) ? kind !== "zone" : kind !== undefined && kind !== "account") return null;
      return LIST[call.input.kind];
    case "cf_search":
      return local("R");
    case "cf_inspect":
      return (kind && INSPECT[kind]?.[call.input.view]) ?? null;
    case "cf_worker_source":
      return kind === "worker" ? sensitive("workers.scripts.content", "workers.versions.get") : null;
    case "cf_metrics": {
      const metric = METRICS[call.input.metric];
      return metric && kinds.every((each) => metric.kinds.includes(each)) ? metric.tuple : null;
    }
    case "cf_events":
      return (kind && EVENTS[call.input.category]?.[kind]) ?? null;
    case "cf_cost":
      return kind === "account" ? sensitive("billing.history.list", "billing.subscriptions.list") : null;
    case "cf_health":
      return (kind && HEALTH[kind]) ?? null;
    case "cf_assess":
      return local("S");
    case "cf_plan":
    case "cf_validate":
      return local("P");
    case "cf_apply":
      return { privilege: "D", operations: APPLY_OPERATIONS };
    case "cf_deploy":
      return { privilege: "D", operations: ["workers.versions.create", "workers.deployments.create"] };
    case "cf_rollback":
      return { privilege: "H", operations: ["workers.deployments.create"] };
    case "cf_job":
      return call.input.action === "stop" ? local("H") : reads("workers.deployments.get", "pages.deployments.get");
    case "cf_incident":
      return local(call.input.mode === "submit" ? "H" : "P");
  }
}
