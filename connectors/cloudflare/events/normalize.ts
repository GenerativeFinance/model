import { SignalError, closed, digest, instant, label, type Json } from "../metrics/basics.ts";

export type Category = "log" | "trace" | "audit" | "security" | "deployment";
export type ActorClass = "person" | "token" | "system" | "unknown";

/** What a provider message can mean here. The message itself is never kept: it may hold personal data or instructions. */
export type EventCode =
  | "exception" | "exceeded_cpu" | "exceeded_memory" | "exceeded_wall_time" | "binding_missing" | "permission_denied"
  | "dependency_timeout" | "dependency_error" | "database_error" | "queue_retry" | "queue_dead_letter" | "rate_limited"
  | "deployed" | "settings_changed" | "permission_changed" | "blocked" | "challenged" | "ok" | "unclassified";

const RULES: readonly (readonly [EventCode, RegExp])[] = [
  ["exceeded_cpu", /\bexceededCpu\b|exceeded CPU time limit|\b1102\b.*cpu/i],
  ["exceeded_memory", /\bexceededMemory\b|exceeded memory limit/i],
  ["exceeded_wall_time", /\bexceededWallTime\b/i],
  ["binding_missing", /binding .{0,60}(not found|missing|undefined)|Cannot read propert.{0,40}of undefined.{0,20}binding/i],
  ["permission_denied", /\b(401|403)\b|permission denied|not authorized|authentication error/i],
  ["dependency_timeout", /(upstream|subrequest|fetch|service).{0,40}(timed? ?out|timeout)/i],
  ["database_error", /\bD1_ERROR\b|database is (locked|unavailable)/i],
  ["dependency_error", /(upstream|subrequest|service).{0,40}(error|failed|unavailable|refused|50[0234])/i],
  ["queue_dead_letter", /dead.?letter/i],
  ["queue_retry", /queue.{0,40}retr/i],
  ["rate_limited", /\b429\b|rate.?limit/i],
  ["exception", /\bexception\b|uncaught|Error:/i],
];
const PLAIN: Partial<Record<Category, EventCode>> = { deployment: "deployed" };
const ACTIONS: Readonly<Record<string, EventCode>> = {
  ok: "ok", block: "blocked", managed_challenge: "challenged", settings_changed: "settings_changed", permission_changed: "permission_changed", deployed: "deployed",
};

export interface EventRecord {
  readonly id: string;
  readonly provider: "cloudflare";
  readonly category: Category;
  readonly ref: string;
  readonly eventTime: number;
  readonly observedTime: number;
  readonly actor: ActorClass;
  readonly route: string | null;
  /** Project-bound hash of the provider's trace ID. */
  readonly trace: string | null;
  readonly span: number | null;
  readonly status: number | null;
  readonly version: string | null;
  readonly code: EventCode;
  /** Digest of the text that was dropped, to compare two copies. */
  readonly textDigest: string | null;
  readonly redacted: boolean;
  readonly skewed: boolean;
}

const REQUIRED = ["id", "category", "ref", "eventTime", "observedTime"];
const OPTIONAL = ["actor", "route", "traceId", "span", "status", "version", "action", "text", "redacted"];
const SKEW = 60_000;

function choose<T extends string>(value: unknown, allowed: readonly T[], reason: string): T {
  if (!allowed.includes(value as T)) throw new SignalError("invalid", reason);
  return value as T;
}

function classify(row: Json, category: Category): EventCode {
  const action = row["action"];
  if (typeof action === "string" && Object.hasOwn(ACTIONS, action)) return ACTIONS[action] ?? "unclassified";
  const text = row["text"];
  if (typeof text === "string") for (const [code, rule] of RULES) if (rule.test(text.slice(0, 2_000))) return code;
  return PLAIN[category] ?? "unclassified";
}

/** One row of an approved, already redacted export. Unknown fields are refused, so a new one cannot leak through. */
export function normalizeEvent(project: string, raw: unknown): EventRecord {
  const row = closed(raw, REQUIRED, OPTIONAL);
  const category = choose(row["category"], ["log", "trace", "audit", "security", "deployment"], "category_unknown");
  const { id, status, span, text, traceId, version, route } = row;
  if (typeof id !== "string" || !/^[A-Za-z0-9._:-]{1,128}$/.test(id)) throw new SignalError("invalid", "event_id_malformed");
  if (status !== undefined && (!Number.isInteger(status) || (status as number) < 100 || (status as number) > 599)) throw new SignalError("invalid", "status_malformed");
  if (span !== undefined && (!Number.isSafeInteger(span) || (span as number) < 0)) throw new SignalError("invalid", "span_malformed");
  if (text !== undefined && (typeof text !== "string" || text.length > 65_536)) throw new SignalError("invalid", "text_malformed");
  if (traceId !== undefined && typeof traceId !== "string") throw new SignalError("invalid", "trace_malformed");
  const eventTime = instant(row["eventTime"]), observedTime = instant(row["observedTime"]);
  return {
    id: digest({ project, id }).slice(0, 24),
    provider: "cloudflare",
    category,
    ref: label(row["ref"]),
    eventTime,
    observedTime,
    actor: row["actor"] === undefined ? "unknown" : choose(row["actor"], ["person", "token", "system", "unknown"], "actor_unknown"),
    route: route === undefined ? null : label(route),
    trace: traceId === undefined ? null : digest({ project, traceId }).slice(0, 24),
    span: span === undefined ? null : (span as number),
    status: status === undefined ? null : (status as number),
    version: version === undefined ? null : label(version),
    code: classify(row, category),
    textDigest: typeof text === "string" ? digest({ project, text }) : null,
    redacted: row["redacted"] === true,
    skewed: eventTime > observedTime + SKEW,
  };
}
