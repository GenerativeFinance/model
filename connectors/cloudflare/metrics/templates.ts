import { DAY, HOUR, MINUTE, SignalError, digest } from "./basics.ts";
import type { Grant, TargetKind } from "./scope.ts";

export type Unit = "count" | "microseconds" | "milliseconds" | "bytes" | "messages";
export type Statistic = "total" | "mean" | "p50" | "p99" | "latest";

export type Metric =
  | "requests" | "errors" | "status" | "cpu_time" | "duration" | "memory"
  | "queue_depth" | "queue_age" | "queue_lag" | "queue_retries"
  | "db_queries" | "db_errors" | "security_events" | "rows_read" | "rows_written";

export type TemplateId =
  | "worker_volume" | "worker_cpu" | "worker_duration" | "worker_memory" | "zone_status"
  | "queue_backlog" | "queue_operations" | "database_activity" | "security_actions";

export interface FieldMap {
  readonly metric: Metric;
  /** Path inside one provider row. */
  readonly path: readonly [string, string] | readonly [string];
  readonly statistic: Statistic;
  readonly unit: Unit;
}

export interface Template {
  readonly id: TemplateId;
  readonly kind: TargetKind;
  readonly grant: Grant;
  readonly node: "accounts" | "zones";
  readonly dataset: string;
  readonly time: string;
  readonly bucketMs: number;
  /** Extra grouping dimension. It becomes part of the row key. */
  readonly group: string | null;
  readonly fields: readonly FieldMap[];
  readonly sampled: "adaptive";
  /** Field paths that Cloudflare's public documentation shows for this dataset, checked on 2026-12-24. */
  readonly documented: readonly string[];
  readonly document: string;
  readonly digest: string;
}

type Shape = Omit<Template, "document" | "digest">;

const PARENT = { accounts: "accountTag", zones: "zoneTag" } as const;
const TARGET: Partial<Record<TargetKind, string>> = { worker: "scriptName", queue: "queueID", database: "databaseId" };

function freeze(shape: Shape): Template {
  const parent = PARENT[shape.node];
  const target = TARGET[shape.kind];
  const groups = new Map<string, string[]>();
  for (const { path } of shape.fields) {
    const [outer, inner] = path;
    groups.set(outer, inner === undefined ? [] : [...(groups.get(outer) ?? []), inner]);
  }
  const wanted = [...groups].map(([outer, inner]) => (inner.length ? `${outer} { ${inner.join(" ")} }` : outer));
  const dimensions = [shape.time, ...(shape.group ? [shape.group] : [])];
  const document = [
    `query ${shape.id}($parent: string, ${target ? "$target: string, " : ""}$from: Time, $to: Time, $limit: uint64) {`,
    `  viewer { ${shape.node}(filter: { ${parent}: $parent }) {`,
    `    ${shape.dataset}(limit: $limit, orderBy: [${dimensions.map((d) => `${d}_ASC`).join(", ")}],`,
    `      filter: { ${target ? `${target}: $target, ` : ""}datetime_geq: $from, datetime_lt: $to }) {`,
    `      ${wanted.join(" ")} avg { sampleInterval } dimensions { ${dimensions.join(" ")} }`,
    "    }",
    "  } }",
    "}",
  ].join("\n");
  return Object.freeze({ ...shape, document, digest: digest({ document, bucketMs: shape.bucketMs }) });
}

const total = (metric: Metric, path: FieldMap["path"]): FieldMap => ({ metric, path, statistic: "total", unit: "count" });

/** Every GraphQL document this package can send. There is no way to add one at run time. */
export const TEMPLATES: Readonly<Record<TemplateId, Template>> = Object.freeze({
  worker_volume: freeze({
    id: "worker_volume", kind: "worker", grant: "analytics", node: "accounts", dataset: "workersInvocationsAdaptive",
    time: "datetimeFiveMinutes", bucketMs: 5 * MINUTE, group: "status", sampled: "adaptive",
    fields: [total("requests", ["sum", "requests"]), total("errors", ["sum", "errors"])],
    documented: ["sum_requests", "sum_errors", "dimensions_status"],
  }),
  worker_cpu: freeze({
    id: "worker_cpu", kind: "worker", grant: "analytics", node: "accounts", dataset: "workersInvocationsAdaptive",
    time: "datetimeFiveMinutes", bucketMs: 5 * MINUTE, group: null, sampled: "adaptive",
    fields: [
      { metric: "cpu_time", path: ["quantiles", "cpuTimeP50"], statistic: "p50", unit: "microseconds" },
      { metric: "cpu_time", path: ["quantiles", "cpuTimeP99"], statistic: "p99", unit: "microseconds" },
    ],
    documented: ["quantiles_cpuTimeP50", "quantiles_cpuTimeP99"],
  }),
  worker_duration: freeze({
    id: "worker_duration", kind: "worker", grant: "analytics", node: "accounts", dataset: "workersInvocationsAdaptive",
    time: "datetimeFiveMinutes", bucketMs: 5 * MINUTE, group: null, sampled: "adaptive",
    fields: [
      { metric: "duration", path: ["quantiles", "wallTimeP50"], statistic: "p50", unit: "microseconds" },
      { metric: "duration", path: ["quantiles", "wallTimeP99"], statistic: "p99", unit: "microseconds" },
    ],
    documented: [],
  }),
  worker_memory: freeze({
    id: "worker_memory", kind: "worker", grant: "analytics", node: "accounts", dataset: "workersInvocationsAdaptive",
    time: "datetimeFiveMinutes", bucketMs: 5 * MINUTE, group: null, sampled: "adaptive",
    fields: [
      { metric: "memory", path: ["quantiles", "memoryUsageBytesP50"], statistic: "p50", unit: "bytes" },
      { metric: "memory", path: ["quantiles", "memoryUsageBytesP99"], statistic: "p99", unit: "bytes" },
    ],
    documented: ["quantiles_memoryUsageBytesP50", "quantiles_memoryUsageBytesP99"],
  }),
  zone_status: freeze({
    id: "zone_status", kind: "zone", grant: "analytics", node: "zones", dataset: "httpRequestsAdaptiveGroups",
    time: "datetimeFiveMinutes", bucketMs: 5 * MINUTE, group: "edgeResponseStatus", sampled: "adaptive",
    fields: [total("status", ["count"])],
    documented: ["count", "avg_sampleInterval"],
  }),
  queue_backlog: freeze({
    id: "queue_backlog", kind: "queue", grant: "queues", node: "accounts", dataset: "queuesBacklogAdaptiveGroups",
    time: "datetimeMinute", bucketMs: MINUTE, group: null, sampled: "adaptive",
    fields: [{ metric: "queue_depth", path: ["avg", "messages"], statistic: "mean", unit: "messages" }],
    documented: ["avg_messages", "dimensions_datetimeMinute"],
  }),
  queue_operations: freeze({
    id: "queue_operations", kind: "queue", grant: "queues", node: "accounts", dataset: "queueMessageOperationsAdaptiveGroups",
    time: "datetimeMinute", bucketMs: MINUTE, group: null, sampled: "adaptive",
    fields: [
      { metric: "queue_lag", path: ["avg", "lagTime"], statistic: "mean", unit: "milliseconds" },
      { metric: "queue_retries", path: ["avg", "retryCount"], statistic: "mean", unit: "count" },
    ],
    documented: ["avg_lagTime", "avg_retryCount", "dimensions_datetimeMinute"],
  }),
  database_activity: freeze({
    id: "database_activity", kind: "database", grant: "analytics", node: "accounts", dataset: "d1AnalyticsAdaptiveGroups",
    time: "datetimeFiveMinutes", bucketMs: 5 * MINUTE, group: null, sampled: "adaptive",
    fields: [
      total("db_queries", ["sum", "readQueries"]),
      total("rows_read", ["sum", "rowsRead"]),
      total("rows_written", ["sum", "rowsWritten"]),
    ],
    documented: ["sum_readQueries", "sum_rowsRead", "sum_rowsWritten"],
  }),
  security_actions: freeze({
    id: "security_actions", kind: "zone", grant: "security", node: "zones", dataset: "firewallEventsAdaptiveGroups",
    time: "datetimeFiveMinutes", bucketMs: 5 * MINUTE, group: "action", sampled: "adaptive",
    fields: [total("security_events", ["count"])],
    documented: ["count", "avg_sampleInterval"],
  }),
});

/** Metrics that no permitted operation provides. They are reported as unavailable, with the reason. */
export const UNSUPPORTED: Readonly<Partial<Record<Metric, string>>> = Object.freeze({
  // The error column is only in the SQL API dataset events.d1Queries. The provider register (issue 60) has no such route.
  db_errors: "only_in_sql_api_not_registered",
});

export function template(id: string): Template {
  if (!Object.hasOwn(TEMPLATES, id)) throw new SignalError("invalid", "template_unknown");
  return TEMPLATES[id as TemplateId];
}

/** Every field path the document asks for, in the form the provider's settings node uses. */
export function requiredFields(shape: Template): string[] {
  return [
    ...shape.fields.map(({ path }) => path.join("_")),
    `dimensions_${shape.time}`,
    ...(shape.group ? [`dimensions_${shape.group}`] : []),
    "avg_sampleInterval",
  ];
}

/** What the provider's settings node says about one dataset for this principal. */
export interface DatasetSettings {
  readonly enabled: boolean;
  readonly availableFields: readonly string[];
  readonly maxPageSize: number;
  readonly maxNumberOfFields: number;
  readonly notOlderThanSeconds: number;
  readonly maxDurationSeconds: number;
}

/** Global limits from Cloudflare's documentation, checked on 2026-12-24. */
export const PROVIDER_LIMITS = Object.freeze({ queriesPerFiveMinutes: 300, accountsPerQuery: 1, zonesPerQuery: 10 });
export const LONGEST_REQUEST = DAY;
export const TYPICAL_DELAY = 5 * MINUTE;
export const SHORTEST_SPLIT = HOUR;
