/**
 * Fixed GraphQL queries. The documents are constants; callers supply only a time window. An answer can be HTTP 200 and
 * still hold errors, and then the data next to them is incomplete.
 */
import { canonical } from "../../contracts/v1/canonical.ts";
import type { Json } from "../../contracts/v1/canonical.ts";
import { ConnectorError } from "../../contracts/v1/errors.ts";
import { API_BASE } from "../../registry/registry.ts";
import { mediaType, parseJson } from "../body.ts";
import type { BuildInput, ProviderAdapter } from "./types.ts";

export const ROW_LIMIT = 1000;
interface Document {
  readonly scope: "account" | "zone";
  readonly node: string;
  /** Name of the variable that carries the resource, or null when the scope is the resource. */
  readonly resource: string | null;
  /** The dataset filters by day or by instant. */
  readonly by: "date" | "datetime";
  readonly text: string;
}
/** `account` or `zone` count as one scope each, which stays inside the limit of one account per query. */
export const DOCUMENTS: Readonly<Record<string, Document>> = {
  "graphql.workers.invocations": {
    scope: "account", node: "workersInvocationsAdaptive", resource: "scriptName", by: "datetime",
    text: `query WorkerInvocations($tag: string!, $scriptName: string!, $start: Time!, $end: Time!, $limit: uint64!) {
  viewer { accounts(filter: { accountTag: $tag }) {
    workersInvocationsAdaptive(limit: $limit, filter: { scriptName: $scriptName, datetime_geq: $start, datetime_lt: $end }, orderBy: [datetime_ASC]) {
      sum { requests errors subrequests }
      avg { sampleInterval }
      quantiles { cpuTimeP50 cpuTimeP99 }
      dimensions { datetime status }
    }
  } }
}`,
  },
  "graphql.d1.analytics": {
    scope: "account", node: "d1AnalyticsAdaptiveGroups", resource: "databaseId", by: "date",
    text: `query D1Analytics($tag: string!, $databaseId: string!, $start: Date!, $end: Date!, $limit: uint64!) {
  viewer { accounts(filter: { accountTag: $tag }) {
    d1AnalyticsAdaptiveGroups(limit: $limit, filter: { databaseId: $databaseId, date_geq: $start, date_leq: $end }, orderBy: [date_ASC]) {
      sum { readQueries writeQueries rowsRead rowsWritten }
      dimensions { date }
    }
  } }
}`,
  },
  // No address, path, query string or user agent is requested.
  "graphql.zones.firewall_events": {
    scope: "zone", node: "firewallEventsAdaptive", resource: null, by: "datetime",
    text: `query FirewallEvents($tag: string!, $start: Time!, $end: Time!, $limit: uint64!) {
  viewer { zones(filter: { zoneTag: $tag }) {
    firewallEventsAdaptive(limit: $limit, filter: { datetime_geq: $start, datetime_lt: $end }, orderBy: [datetime_ASC]) {
      action source datetime
    }
  } }
}`,
  },
};

const documentOf = (id: string): Document => {
  const document = Object.hasOwn(DOCUMENTS, id) ? DOCUMENTS[id] : undefined;
  if (!document) throw new ConnectorError("unsupported_operation");
  return document;
};
const isRecord = (value: unknown): value is Record<string, Json> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;

function axisValue(value: unknown, by: Document["by"]): value is string {
  if (typeof value !== "string" || !(by === "date" ? DATE : TIME).test(value)) return false;
  const ms = Date.parse(value);
  if (!Number.isFinite(ms)) return false;
  const canonical = new Date(ms).toISOString();
  return value === (by === "date" ? canonical.slice(0, 10) : canonical.replace(".000Z", "Z"));
}

/** Recheck the complete variable shape at the final network boundary. The gateway still owns resource authorization. */
export function reviewedGraphqlScope(id: string, body: Buffer): { scope: Document["scope"]; tag: string } | null {
  const document = Object.hasOwn(DOCUMENTS, id) ? DOCUMENTS[id] : undefined;
  if (!document || body.length > 4096) return null;
  const input = parseJson(body);
  if (!isRecord(input) || input["query"] !== document.text || Object.keys(input).length !== 2) return null;
  const variables = input["variables"];
  if (!isRecord(variables) || Object.keys(variables).length !== (document.resource ? 5 : 4)) return null;
  const { tag, start, end, limit } = variables;
  if (
    typeof tag !== "string" || !/^[0-9a-f]{32}$/.test(tag) || limit !== ROW_LIMIT ||
    !axisValue(start, document.by) || !axisValue(end, document.by) ||
    (document.by === "date" ? start > end : start >= end)
  ) return null;
  if (document.resource) {
    const resource = variables[document.resource];
    if (typeof resource !== "string" || !/^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,254}$/.test(resource)) return null;
  }
  // Only accept the builder's canonical bytes, including an unambiguous single value for every key.
  if (!Buffer.from(canonical(input)).equals(body)) return null;
  return { scope: document.scope, tag };
}

function windowOf(body: Json | undefined): { start: string; end: string } {
  if (!isRecord(body) || Object.keys(body).sort().join() !== "end,start") throw new ConnectorError("request_malformed");
  const { start, end } = body;
  if (!axisValue(start, "datetime") || !axisValue(end, "datetime") || start >= end) {
    throw new ConnectorError("request_malformed");
  }
  return { start, end };
}

/** The provider's message is compared with documented texts and then dropped. */
function failure(errors: readonly Json[]): ConnectorError {
  const text = errors.map((error) => (isRecord(error) ? String(error["message"]) : "")).join("\n").toLowerCase();
  if (/rate limiter budget|too many nodes|excessive resources/.test(text)) return new ConnectorError("rate_limited");
  if (/not authorized|does not have access/.test(text)) return new ConnectorError("provider_forbidden");
  if (/unauthorized|authentication/.test(text)) return new ConnectorError("provider_unauthenticated");
  if (/try again later|internal server error/.test(text)) return new ConnectorError("provider_unavailable");
  if (/unknown field|error parsing/.test(text)) return new ConnectorError("provider_schema_changed");
  return new ConnectorError("provider_rejected");
}

export const graphqlAdapter: ProviderAdapter = {
  build({ operation, target, body }: BuildInput) {
    const document = documentOf(operation.id);
    const { start, end } = windowOf(body);
    const tag = document.scope === "zone" ? target.zoneId : target.accountId;
    if (!tag) throw new ConnectorError("request_malformed");
    // The end is excluded, so a window that ends at midnight does not touch that day.
    const lastDay = new Date(Date.parse(end) - 1000).toISOString().slice(0, 10);
    const variables = {
      tag,
      limit: ROW_LIMIT,
      start: document.by === "date" ? start.slice(0, 10) : start,
      end: document.by === "date" ? lastDay : end,
      ...(document.resource ? { [document.resource]: target.nativeId } : {}),
    };
    return {
      operationId: operation.id,
      audience: "graphql" as const,
      method: "POST",
      url: `${API_BASE}/graphql`,
      headers: { accept: "application/json", "content-type": "application/json" },
      body: Buffer.from(canonical({ query: document.text, variables })),
    };
  },

  read({ operation, body: input }: BuildInput, { headers, body }) {
    if (mediaType(headers) !== "application/json") throw new ConnectorError("provider_schema_changed");
    const document = documentOf(operation.id);
    const answer = parseJson(body);
    if (!isRecord(answer) || !("data" in answer)) throw new ConnectorError("provider_schema_changed");
    const errors = answer["errors"] ?? null;
    if (errors !== null && !Array.isArray(errors)) throw new ConnectorError("provider_schema_changed");
    const failed = errors !== null && errors.length > 0;
    const viewer = isRecord(answer["data"]) ? answer["data"]["viewer"] : null;
    const scopes = isRecord(viewer) ? viewer[document.scope === "zone" ? "zones" : "accounts"] : null;
    const scope: Json | undefined = Array.isArray(scopes) ? scopes[0] : undefined;
    const rows = isRecord(scope) ? scope[document.node] : null;
    if (!Array.isArray(rows)) throw failed ? failure(errors) : new ConnectorError("provider_schema_changed");
    if (Array.isArray(scopes) && scopes.length !== 1) throw new ConnectorError("provider_schema_changed");
    const { start, end } = windowOf(input);
    const wholeDays = start.endsWith("T00:00:00Z") && end.endsWith("T00:00:00Z");
    const gaps = [
      ...(failed ? ["provider_partial"] : []),
      ...(rows.length >= ROW_LIMIT ? ["row_limit"] : []),
      ...(document.by === "date" && !wholeDays ? ["whole_days_only"] : []),
    ];
    return { value: rows, items: null, next: null, total: rows.length, revision: null, gaps };
  },
};
