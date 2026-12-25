// The settings that `cf_apply` can change: how each is read, compared and sent. Every other kind of change is refused here.
import { ConnectorError } from "../index.ts";
import type { HandlerScope, Json, ResourceBinding } from "../index.ts";
import { Refusal } from "../plans/core.ts";
import type { JsonObject } from "../plans/core.ts";

export interface Family {
  /** Session B's names for the operation and the kind. */
  readonly operation: string;
  readonly kind: string;
  readonly target: ResourceBinding["kind"];
  readonly sends: string;
  /** Only the fields that this change covers, in the terms of the plan. A missing one is an error, never a default. */
  read(scope: HandlerScope, target: ResourceBinding): Promise<JsonObject>;
  body(desired: JsonObject): Json;
}

type Type = "string" | "number" | "boolean";
export function field(value: Json | undefined, name: string, type: Type): string | number | boolean {
  const found = (value as JsonObject | null | undefined)?.[name];
  if (typeof found !== type || found === "") throw new ConnectorError("provider_schema_changed");
  return found as string | number | boolean;
}

/** There is no request for a single one of these, so it is looked up in the list. */
async function inList(scope: HandlerScope, target: ResourceBinding, operation: string): Promise<JsonObject> {
  let cursor: string | undefined;
  for (let page = 0; page < 5; page++) {
    const { items, coverage } = await scope.gateway.list(operation, { target }, { limit: 100, ...(cursor === undefined ? {} : { cursor }) },
      (item) => ({ key: String(field(item, "id", "string")), value: item as JsonObject }));
    const found = items.filter((item) => item["id"] === target.nativeId);
    if (found.length === 1) return found[0]!;
    if (coverage.complete) throw new ConnectorError("provider_not_found");
    if (coverage.nextCursor === null) break;
    cursor = coverage.nextCursor;
  }
  throw new ConnectorError("coverage_incomplete");
}

export const FAMILIES: Readonly<Record<string, Family>> = {
  "queue.update": {
    operation: "update", kind: "queue", target: "queue", sends: "queues.edit",
    read: async (scope, target) => {
      const { value } = await scope.gateway.read("queues.get", { target });
      const settings = (value as JsonObject | null)?.["settings"];
      return {
        name: field(value, "queue_name", "string"),
        retentionSeconds: field(settings, "message_retention_period", "number"), deliveryDelaySeconds: field(settings, "delivery_delay", "number"),
      };
    },
    body: (d) => ({ queue_name: d["name"]!, settings: { message_retention_period: d["retentionSeconds"]!, delivery_delay: d["deliveryDelaySeconds"]! } }),
  },
  "kv_namespace.update": {
    operation: "update", kind: "kv", target: "kv_namespace", sends: "kv.namespaces.update",
    read: async (scope, target) => ({ name: field(await inList(scope, target, "kv.namespaces.list"), "title", "string") }),
    body: (d) => ({ title: d["name"]! }),
  },
  "dns_record.update": {
    operation: "update", kind: "dns_record", target: "dns_record", sends: "dns.records.edit",
    read: async (scope, target) => {
      const { value } = await scope.gateway.read("dns.records.get", { target });
      return {
        type: field(value, "type", "string"), name: field(value, "name", "string"), content: field(value, "content", "string"),
        ttl: field(value, "ttl", "number"), proxied: field(value, "proxied", "boolean"),
      };
    },
    body: (d) => ({ type: d["type"]!, name: d["name"]!, content: d["content"]!, ttl: d["ttl"]!, proxied: d["proxied"]! }),
  },
  "worker_route.update": {
    operation: "update", kind: "worker_route", target: "worker_route", sends: "workers.routes.update",
    read: async (scope, target) => {
      const route = await inList(scope, target, "workers.routes.list");
      return { pattern: field(route, "pattern", "string"), worker: field(route, "script", "string") };
    },
    body: (d) => ({ pattern: d["pattern"]!, script: d["worker"]! }),
  },
  "worker.configure": {
    operation: "update", kind: "worker", target: "worker", sends: "workers.settings.edit",
    read: async (scope, target) => {
      const { value } = await scope.gateway.read("workers.settings.get", { target });
      return { observability: field((value as JsonObject | null)?.["observability"], "enabled", "boolean"), logpush: field(value, "logpush", "boolean") };
    },
    body: (d) => ({ settings: { observability: { enabled: d["observability"]! }, logpush: d["logpush"]! } }),
  },
};

/** Each of these needs a safeguard that a settings change does not have, so none of them slips through this path. */
const SEPARATE: Readonly<Record<string, string>> = {
  migrate: "migration_not_through_connector", rotateSecret: "secret_not_through_connector", retire: "removal_not_through_connector", create: "create_not_through_connector",
};
const PROTECTED = ["ruleset", "access_app", "access_policy", "zone_setting"];

export function familyOf(change: { readonly kind: string; readonly action: string }): Family {
  const found = Object.hasOwn(FAMILIES, `${change.kind}.${change.action}`) ? FAMILIES[`${change.kind}.${change.action}`] : undefined;
  if (found !== undefined) return found;
  const code = Object.hasOwn(SEPARATE, change.action) ? SEPARATE[change.action]! : PROTECTED.includes(change.kind) ? "security_rule_not_through_connector" : "connector_plan_unsupported";
  throw new Refusal(code, `${change.kind}.${change.action} is not carried out through the connector`);
}
