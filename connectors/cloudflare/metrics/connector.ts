/**
 * Tool handlers of this session for the connector contract of session A (pull request 91, head 74956ef).
 *
 * All imports from the contract are types, so this file runs without that package, but it type-checks only next to it.
 * The host passes `fail`, which makes the contract's own error class. Handlers read only through `scope.gateway`.
 */
import type { Json } from "../contracts/v1/canonical.ts";
import type { ResourceBinding } from "../contracts/v1/context.ts";
import type { Reason } from "../contracts/v1/errors.ts";
import type { HandlerScope, ToolHandler, ToolHandlers } from "../contracts/v1/ports.ts";
import type { ToolCall, ToolData } from "../contracts/v1/tools.ts";
import type { IssueDraft } from "../incident/draft.ts";
import { DAY, MINUTE, SignalError, byText, digest, instant, stamp, type Window } from "./basics.ts";
import { assessHealth, type HealthPolicy, type Probe } from "./health.ts";
import { monitoringNeed, type GrantAnswer, type Signal } from "./grants.ts";
import type { Point, Series } from "./query.ts";

export interface ConnectorParts {
  readonly fail: (reason: Reason) => Error;
  /** Registered checks by `checkId`. A caller can choose one and never write one. */
  readonly checks: ReadonlyMap<string, HealthPolicy>;
  /** Owned health endpoint of a check. Without it the state of a Worker stays unknown. */
  readonly probe?: (checkId: string) => Promise<Probe | null>;
  /** Signals that the owner granted for this one resource. Without the port only the host's policy decides. */
  readonly monitoring?: (project: string, env: string, ref: string, signal: Signal) => GrantAnswer;
  /** Finds the draft of a case that the host stored for exactly these findings of this project. */
  readonly draft?: (project: string, findings: readonly string[], timeline: string) => Promise<IssueDraft | null>;
}

type Sample = ToolData<"cf_metrics">["samples"][number];
type Event = ToolData<"cf_events">["events"][number];
interface Counted { readonly at: number; readonly values: Readonly<Record<string, number>>; readonly status: string | null; readonly interval: number | null }

const FIVE = 5 * MINUTE;
const codeOf = (text: string): string => text.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^[^a-z]+|_+$/g, "").slice(0, 64) || "other";
const sorted = (gaps: Iterable<string>): string[] => [...new Set(gaps)].sort(byText);

export function createHandlers({ fail, checks, probe, draft, monitoring }: ConnectorParts): ToolHandlers {
  const changed = (): Error => fail("provider_schema_changed");
  const object = (value: Json | undefined): Readonly<Record<string, Json>> => {
    if (typeof value !== "object" || value === null || Array.isArray(value)) throw changed();
    return value as Readonly<Record<string, Json>>;
  };
  const list = (value: Json): readonly Json[] => {
    if (!Array.isArray(value)) throw changed();
    return value as readonly Json[];
  };
  const whole = (value: Json | undefined): number => {
    if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) throw changed();
    return value;
  };
  const time = (value: Json | undefined): number => {
    // Some answers carry microseconds.
    try { return instant(typeof value === "string" ? value.replace(/(\.\d{3})\d+Z$/, "$1Z") : value); } catch { throw changed(); }
  };
  const span = (window: { readonly start: string; readonly end: string }): Window => ({ from: Date.parse(window.start), to: Date.parse(window.end) });
  const only = (scope: HandlerScope): ResourceBinding => {
    const [target] = scope.targets;
    if (!target) throw fail("request_malformed");
    return target;
  };

  /** Every resource of the call is checked before the first read, so a refusal costs no provider call. */
  const permitted = (call: ToolCall, scope: HandlerScope): void => {
    if (!monitoring) return;
    for (const { ref, kind, env } of scope.targets) {
      const need = monitoringNeed(call, kind);
      if (!need) throw fail("unsupported_operation");
      for (const signal of need.signals) {
        const answer = monitoring(scope.context.project, env, ref, signal);
        if (answer !== "granted") throw fail(answer === "not_granted" ? "capability_missing" : "scope_revoked");
      }
    }
  };

  async function invocations(scope: HandlerScope, target: ResourceBinding, window: Window): Promise<{ rows: Counted[]; gaps: readonly string[] }> {
    const body = { start: stamp(window.from), end: stamp(window.to) };
    const { value, gaps } = await scope.gateway.read("graphql.workers.invocations", { target, body });
    const rows = list(value).map((raw): Counted => {
      const row = object(raw), sum = object(row["sum"]), dimensions = object(row["dimensions"]), quantiles = object(row["quantiles"]);
      const interval = object(row["avg"] ?? {})["sampleInterval"] ?? null;
      if (interval !== null && (typeof interval !== "number" || !Number.isFinite(interval) || interval < 1)) throw changed();
      const at = time(dimensions["datetime"]), { status } = dimensions, p99 = quantiles["cpuTimeP99"];
      if (at < window.from || at >= window.to || typeof status !== "string" || typeof p99 !== "number" || !Number.isFinite(p99) || p99 < 0) throw changed();
      return { at, status, interval, values: { requests: whole(sum["requests"]), errors: whole(sum["errors"]), cpu: p99 } };
    });
    return { rows, gaps };
  }

  /** Without a sample interval nobody can tell a count from an estimate. The result says so. */
  const UNKNOWN_SAMPLING = "sampling_unknown";

  function bucketed(ref: string, rows: readonly Counted[], key: string, unit: string, window: Window, size: number, whole_: boolean): { samples: Sample[]; gaps: string[] } {
    const groups = new Map<number, Counted[]>();
    for (const row of rows) {
      const from = window.from + Math.floor((row.at - window.from) / size) * size;
      groups.set(from, [...(groups.get(from) ?? []), row]);
    }
    const samples: Sample[] = [], gaps: string[] = rows.some((row) => row.interval === null) ? [UNKNOWN_SAMPLING] : [];
    for (let from = window.from; from < window.to; from += size) {
      const found = groups.get(from);
      // An absent bucket can mean no traffic or no data. It gets no sample, and never a zero.
      if (!found) { gaps.push("bucket_not_reported"); continue; }
      // Percentiles of several rows have no common percentile.
      if (key === "cpu" && found.length > 1) { gaps.push("percentile_not_mergeable"); continue; }
      const value = found.reduce((sum, row) => sum + (row.values[key] ?? 0), 0);
      samples.push({ ref, at: stamp(from), value: key === "cpu" ? String(Math.round(value)) : String(value), unit, sampled: found.some((row) => row.interval !== 1), coverage: whole_ && from + size <= window.to ? "full" : "partial" });
    }
    return { samples, gaps };
  }

  async function samplesOf(scope: HandlerScope, target: ResourceBinding, metric: string, window: Window, size: number): Promise<{ samples: Sample[]; gaps: readonly string[] }> {
    const { ref } = target;
    if (metric === "queueDepth") {
      const now = scope.clock.now();
      // The provider knows only the current depth. It must not stand for a time in the past.
      if (now < window.from || now >= window.to + size) return { samples: [], gaps: ["current_value_only"] };
      const { value, gaps } = await scope.gateway.read("queues.metrics.get", { target });
      const depth = whole(object(value)["backlog_count"]);
      return { samples: [{ ref, at: stamp(Math.floor(now / 1000) * 1000), value: String(depth), unit: "messages", sampled: false, coverage: "full" }], gaps: [...gaps, "current_value_only"] };
    }
    const body = { start: stamp(window.from), end: stamp(window.to) };
    if (metric === "usage") {
      if (size !== DAY) throw fail("request_malformed");
      const { value, gaps } = await scope.gateway.read("graphql.d1.analytics", { target, body });
      const units = { readQueries: "read_queries", writeQueries: "write_queries", rowsRead: "rows_read", rowsWritten: "rows_written" };
      const samples = list(value).flatMap((raw) => {
        const row = object(raw), sum = object(row["sum"]), { date } = object(row["dimensions"]);
        const at = time(`${String(date)}T00:00:00Z`);
        if (at + DAY <= window.from || at >= window.to) throw changed();
        const coverage = at >= window.from && at + DAY <= window.to && gaps.length === 0 ? ("full" as const) : ("partial" as const);
        return Object.entries(units).map(([name, unit]) => ({ ref, at: stamp(at), value: String(whole(sum[name])), unit, sampled: true, coverage }));
      });
      return { samples, gaps: [...gaps, samples.length ? UNKNOWN_SAMPLING : "bucket_not_reported"] };
    }
    if (metric === "security") {
      const { value, gaps } = await scope.gateway.read("graphql.zones.firewall_events", { target, body });
      const rows = list(value).map((raw): Counted => ({ at: time(object(raw)["datetime"]), status: null, interval: null, values: { events: 1 } }));
      if (rows.some((row) => row.at < window.from || row.at >= window.to)) throw changed();
      const made = bucketed(ref, rows, "events", "events", window, size, gaps.length === 0);
      return { samples: made.samples, gaps: [...gaps, ...made.gaps] };
    }
    // `status` as well: a sample of the contract has no field for the group, so its rows could not be told apart.
    if (metric !== "requests" && metric !== "errors" && metric !== "cpu") throw fail("unsupported_operation");
    const { rows, gaps } = await invocations(scope, target, window);
    const made = bucketed(ref, rows, metric, metric === "cpu" ? "p99_microseconds" : "count", window, size, gaps.length === 0);
    return { samples: made.samples, gaps: [...gaps, ...made.gaps] };
  }

  const metrics: ToolHandler<"cf_metrics"> = async (input, scope) => {
    permitted({ tool: "cf_metrics", input }, scope);
    const window = span(input.window), all: Sample[] = [], gaps: string[] = [];
    for (const target of scope.targets) {
      const found = await samplesOf(scope, target, input.metric, window, input.bucketSeconds * 1000);
      all.push(...found.samples);
      gaps.push(...found.gaps);
    }
    const page = scope.slice(all, input.page, digest(all));
    const missing = sorted([...page.coverage.gaps, ...gaps]);
    return { data: { samples: [...page.items] }, coverage: { ...page.coverage, gaps: missing, complete: page.coverage.complete && missing.length === 0 } };
  };

  function series(ref: string, rows: readonly Counted[], metric: "requests" | "errors", window: Window, now: number, partial: boolean): Series {
    const groups = new Map<string, Counted[]>();
    for (const row of rows) {
      const key = `${window.from + Math.floor((row.at - window.from) / FIVE) * FIVE}/${row.status}`;
      groups.set(key, [...(groups.get(key) ?? []), row]);
    }
    const points = [...groups.values()].map((group): Point => {
      const [first] = group as [Counted, ...Counted[]], from = window.from + Math.floor((first.at - window.from) / FIVE) * FIVE;
      const value = group.reduce((sum, row) => sum + (row.values[metric] ?? 0), 0);
      const known = group.flatMap((row) => (row.interval === null ? [] : [row.interval]));
      // Weighted by value, so that `effectiveCount` of the joined points equals that of the rows.
      const weighted = group.reduce((sum, row) => sum + (row.values[metric] ?? 0) * (row.interval ?? 1), 0);
      const joint = value > 0 ? weighted / value : Math.max(1, ...known);
      return { from, to: from + FIVE, group: first.status, value, sampleInterval: known.length < group.length ? null : joint };
    }).sort((x, y) => x.from - y.from || byText(x.group ?? "", y.group ?? ""));
    const intervals = points.map((point) => point.sampleInterval);
    const sampling = !points.length || intervals.includes(null) ? "unknown" : intervals.every((each) => each === 1) ? "exact" : "sampled";
    const buckets = (window.to - window.from) / FIVE, seen = new Set(points.map((p) => p.from)).size;
    return {
      ref, metric, statistic: "total", unit: "count", window, bucketMs: FIVE, points, gaps: [], coverageBps: Math.floor((seen * 10_000) / buckets), sampling,
      state: seen === 0 ? "unavailable" : seen < buckets || partial ? "partial" : "complete", reason: seen === 0 ? "not_reported" : null,
      observedAt: now, newest: points.at(-1)?.to ?? null, source: null,
    };
  }

  const health: ToolHandler<"cf_health"> = async (input, scope) => {
    permitted({ tool: "cf_health", input }, scope);
    const target = only(scope), policy = checks.get(input.checkId);
    if (!policy || policy.ref !== target.ref) throw fail("resource_not_assigned");
    if (target.kind !== "worker") throw fail("dependency_missing");
    const window = span(input.window), now = scope.clock.now();
    if (window.from % FIVE || window.to % FIVE) throw fail("request_malformed");
    const { rows, gaps } = await invocations(scope, target, window);
    const about = (metric: "requests" | "errors"): Series => series(target.ref, rows, metric, window, now, gaps.length > 0);
    // What the operations of this call cannot read stays null, and the engine answers "unknown" for it.
    const verdict = assessHealth(policy, {
      now, requests: about("requests"), errors: about("errors"), status: null, latency: null, budgetRequests: null, budgetErrors: null,
      probe: (await probe?.(input.checkId)) ?? null, queue: null, deployment: null, review: null, bindings: null, dependencies: new Map(),
    });
    // The contract has no word for a wrong configuration. It stays visible as a reason.
    const state = { healthy: "healthy", degraded: "degraded", unavailable: "unhealthy", unknown: "unknown", configuration_mismatch: "degraded" } as const;
    const reasons = verdict.state === "configuration_mismatch" ? ["configuration_mismatch", ...verdict.reasons] : verdict.reasons;
    const newest = about("requests").newest;
    return {
      data: { state: state[verdict.state], reasons: sorted(reasons.map(codeOf)), freshness: newest === null ? null : stamp(newest), version: null },
      coverage: { complete: gaps.length === 0, gaps: sorted(gaps), nextCursor: null },
    };
  };

  /** Only fixed words leave. The provider's own text, actor and address are dropped. */
  const event = (project: string, at: number, type: string, summary: string, raw: Json): Event =>
    ({ at: stamp(Math.floor(at / 1000) * 1000), type, version: null, summary, evidenceRef: `evt-${digest({ project, raw }).slice(0, 24)}` });
  const AUDIT: Readonly<Record<string, string>> = { create: "audit_create", update: "audit_update", delete: "audit_delete", view: "audit_view" };
  const ACTIONS: Readonly<Record<string, string>> = { block: "blocked", challenge: "challenged", managed_challenge: "challenged", jschallenge: "challenged", log: "logged", skip: "skipped", allow: "allowed" };
  const own = (from: Readonly<Record<string, string>>, key: Json | undefined, or: string): string => (typeof key === "string" && Object.hasOwn(from, key) ? from[key] ?? or : or);

  const events: ToolHandler<"cf_events"> = async (input, scope) => {
    permitted({ tool: "cf_events", input }, scope);
    const target = only(scope), window = span(input.window), { project } = scope.context;
    const inside = (at: number): boolean => at >= window.from && at < window.to;
    const listed = (operation: string, query: Record<string, string>, make: (row: Readonly<Record<string, Json>>, raw: Json) => { at: number; event: Event }) =>
      scope.gateway.list(operation, { target, query }, input.page, (raw) => {
        const row = object(raw), { id } = row;
        if (typeof id !== "string") throw changed();
        const made = make(row, raw);
        return inside(made.at) ? { key: digest(id), value: made.event } : null;
      });
    const since = { since: input.window.start };
    if (input.category === "deployment") {
      const operation = target.kind === "worker" ? "workers.deployments.list" : "pages.deployments.list";
      const { items, coverage } = await listed(operation, target.kind === "worker" ? { ...since, until: input.window.end } : {}, (row, raw) => {
        const at = time(row["created_on"]);
        return { at, event: event(project, at, "deployed", "A version was deployed.", raw) };
      });
      return { data: { events: [...items] }, coverage };
    }
    if (input.category === "audit") {
      const { items, coverage } = await listed("accounts.audit.list", { ...since, before: input.window.end }, (row, raw) => {
        const action = object(row["action"]), at = time(action["time"]), type = own(AUDIT, action["type"], "audit_other");
        return { at, event: event(project, at, type, action["result"] === "success" ? "The change succeeded." : "The change did not succeed or its result is unknown.", raw) };
      });
      return { data: { events: [...items] }, coverage };
    }
    if (input.category === "security") {
      const { value, gaps } = await scope.gateway.read("graphql.zones.firewall_events", { target, body: { start: input.window.start, end: input.window.end } });
      const all = list(value).map((raw) => {
        const row = object(raw), at = time(row["datetime"]);
        if (!inside(at)) throw changed();
        return event(project, at, own(ACTIONS, row["action"], "security_other"), "A security rule acted on a request.", raw);
      });
      const page = scope.slice(all, input.page, digest(all));
      const missing = sorted([...gaps, UNKNOWN_SAMPLING]);
      return { data: { events: [...page.items] }, coverage: { ...page.coverage, gaps: missing, complete: false } };
    }
    // Logs and traces need an approved, already redacted export. The telemetry operation is held back in the register.
    throw fail("dependency_missing");
  };

  const cost: ToolHandler<"cf_cost"> = (input) =>
    // Bills belong to the whole account and cannot be read without an authorized source. There is no estimate without usage rows and rates.
    Promise.reject(fail(input.mode === "reported" ? "operation_disabled" : "dependency_missing"));

  const incident: ToolHandler<"cf_incident"> = async (input, scope) => {
    if (input.mode === "submit") throw fail("operation_disabled");
    if (!draft) throw fail("dependency_missing");
    const found = await draft(scope.context.project, input.findingRefs, input.timelineDigest);
    if (!found) throw fail("resource_not_assigned");
    return { data: { issueDraftDigest: found.digest, issueURL: null, dedupeKey: digest(found.dedupeKey) } };
  };

  const guard = <I, O>(handler: (input: I, scope: HandlerScope) => Promise<O>) => async (input: I, scope: HandlerScope): Promise<O> => {
    try { return await handler(input, scope); } catch (error) {
      if (error instanceof SignalError) throw fail(error.code === "invalid" ? "provider_schema_changed" : "internal");
      throw error;
    }
  };
  return { cf_metrics: guard(metrics), cf_health: guard(health), cf_events: guard(events), cf_cost: guard(cost), cf_incident: guard(incident) };
}
