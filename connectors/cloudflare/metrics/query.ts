import { SignalError, byText, instant, must, record, stamp, type Window } from "./basics.ts";
import { plan, request, type Gap, type GapReason, type SignalRequest } from "./plan.ts";
import { authorize, type Scope } from "./scope.ts";
import {
  TYPICAL_DELAY, UNSUPPORTED, template, type DatasetSettings, type Metric, type Statistic, type TemplateId, type Unit,
} from "./templates.ts";

export interface SignalResponse {
  readonly status: number;
  readonly retryAfterSeconds: number | null;
  readonly bytes: number;
  readonly body: unknown;
}

/** The transport belongs to session A. It must send only the document whose digest it is given. */
export interface SignalPort {
  send(request: SignalRequest): Promise<SignalResponse>;
}

export interface CallBudget {
  readonly maxCalls: number;
  readonly maxBytes: number;
  readonly deadline: number;
}

export interface Clock {
  now(): number;
  sleep(milliseconds: number): Promise<void>;
}

export interface Point extends Window {
  /** Null when nothing was reported. A reported zero is 0. */
  readonly value: number | null;
  readonly group: string | null;
  /** 1 means every event was counted. Null means that the provider did not say. */
  readonly sampleInterval: number | null;
}

export type Sampling = "exact" | "sampled" | "unknown";

export interface Series {
  readonly ref: string;
  readonly metric: Metric;
  readonly statistic: Statistic;
  readonly unit: Unit;
  readonly window: Window;
  readonly bucketMs: number;
  readonly points: readonly Point[];
  readonly gaps: readonly Gap[];
  readonly coverageBps: number;
  readonly sampling: Sampling;
  readonly state: "complete" | "partial" | "unavailable";
  readonly reason: string | null;
  readonly observedAt: number;
  /** End of the newest bucket that has a value. */
  readonly newest: number | null;
  readonly source: { readonly template: string; readonly digest: string } | null;
}

export interface Usage {
  readonly calls: number;
  readonly bytes: number;
  readonly retries: number;
}

export interface QueryResult {
  readonly series: readonly Series[];
  readonly usage: Usage;
}

const RETRIES = 2;
const LONGEST_WAIT = 10_000;

interface Row {
  readonly at: number;
  readonly group: string | null;
  readonly values: readonly (number | null)[];
  readonly sampleInterval: number | null;
}

class PartFailed extends Error {
  readonly gap: GapReason;
  readonly retry: boolean;
  readonly waitMs: number;
  constructor(gap: GapReason, retry: boolean, waitMs = 0) {
    super(gap);
    this.gap = gap;
    this.retry = retry;
    this.waitMs = waitMs;
  }
}

function measured(value: unknown): number | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) throw new PartFailed("malformed_response", false);
  return value;
}

function decode(id: TemplateId, part: Window, response: SignalResponse): Row[] {
  const shape = template(id);
  if (response.status === 429) throw new PartFailed("rate_limited", true, (response.retryAfterSeconds ?? 1) * 1000);
  if (response.status >= 500) throw new PartFailed("provider_error", true, 200);
  if (response.status !== 200) throw new PartFailed("provider_error", false);
  try {
    const body = record(response.body);
    // GraphQL answers 200 for a failed query. Data next to an error may be incomplete, so none of it is used.
    if (body["errors"] !== null && body["errors"] !== undefined && !(Array.isArray(body["errors"]) && body["errors"].length === 0)) {
      throw new PartFailed("provider_error", false);
    }
    const parents = record(record(body["data"])["viewer"])[shape.node];
    if (!Array.isArray(parents) || parents.length !== 1) throw new PartFailed("malformed_response", false);
    const rows = record(parents[0])[shape.dataset];
    if (!Array.isArray(rows)) throw new PartFailed("malformed_response", false);
    return rows.map((raw) => {
      const row = record(raw);
      const dimensions = record(row["dimensions"]);
      const at = instant(dimensions[shape.time]);
      if (at < part.from || at >= part.to || at % shape.bucketMs) throw new PartFailed("malformed_response", false);
      const found = shape.group === null ? null : dimensions[shape.group];
      if (shape.group !== null && typeof found !== "string" && typeof found !== "number") throw new PartFailed("malformed_response", false);
      const values = shape.fields.map(({ path }) => {
        const [outer, inner] = path;
        return measured(inner === undefined ? row[outer] : record(row[outer])[inner]);
      });
      const interval = measured(record(row["avg"] ?? {})["sampleInterval"]);
      if (interval !== null && interval < 1) throw new PartFailed("malformed_response", false);
      return { at, group: found === null ? null : String(found).slice(0, 40), values, sampleInterval: interval };
    });
  } catch (error) {
    if (error instanceof PartFailed) throw error;
    throw new PartFailed("malformed_response", false);
  }
}

function unavailable(ref: string, metric: Metric, window: Window, now: number, reason: string): Series {
  return {
    ref, metric, statistic: "total", unit: "count", window, bucketMs: window.to - window.from, points: [], gaps: [],
    coverageBps: 0, sampling: "unknown", state: "unavailable", reason, observedAt: now, newest: null, source: null,
  };
}

export function unsupported(scope: Scope, ref: string, metric: Metric, window: Window, now: number): Series {
  authorize(scope, ref, "analytics");
  return unavailable(ref, metric, window, now, UNSUPPORTED[metric] ?? "metric_unknown");
}

/** Joins neighbouring gaps with the same reason, so that a long outage is one line. */
export function mergeGaps(gaps: readonly Gap[]): Gap[] {
  const out: Gap[] = [];
  for (const gap of [...gaps].sort((a, b) => a.from - b.from || byText(a.reason, b.reason))) {
    const last = out.at(-1);
    if (last && last.reason === gap.reason && gap.from <= last.to) out[out.length - 1] = { ...last, to: Math.max(last.to, gap.to) };
    else out.push(gap);
  }
  return out;
}

/**
 * Runs one fixed template for one owned resource. Failure of a part leaves a gap with its reason. Nothing is filled in:
 * a bucket without a row has no value, because the provider does not say whether it was idle or not collected.
 */
export async function query(
  scope: Scope, ref: string, id: TemplateId, window: Window, settings: DatasetSettings | undefined,
  port: SignalPort, clock: Clock, budget: CallBudget,
): Promise<QueryResult> {
  const shape = template(id);
  const target = authorize(scope, ref, shape.grant);
  if (target.kind !== shape.kind) throw new SignalError("invalid", "target_kind_mismatch");
  if (settings === undefined) {
    const now = clock.now();
    return { series: shape.fields.map((f) => unavailable(ref, f.metric, window, now, "dataset_settings_unknown")), usage: { calls: 0, bytes: 0, retries: 0 } };
  }
  let planned;
  try {
    planned = plan(shape, window, settings, clock.now());
  } catch (error) {
    if (!(error instanceof SignalError) || error.code !== "unavailable") throw error;
    const { reason } = error;
    return { series: shape.fields.map((f) => unavailable(ref, f.metric, window, clock.now(), reason)), usage: { calls: 0, bytes: 0, retries: 0 } };
  }
  const gaps: Gap[] = [...planned.gaps];
  const rows = new Map<string, Row>();
  const conflicts = new Set<number>();
  let calls = 0, bytes = 0, retries = 0;

  const fetchPart = async (part: Window): Promise<Row[]> => {
    for (let attempt = 0; ; attempt += 1) {
      if (calls >= budget.maxCalls || bytes >= budget.maxBytes) throw new PartFailed("budget_exhausted", false);
      if (clock.now() >= budget.deadline) throw new PartFailed("timeout", false);
      calls += 1;
      let failure: PartFailed;
      try {
        const response = await port.send(request(shape, target, part, planned.limit));
        bytes += response.bytes;
        return decode(id, part, response);
      } catch (error) {
        // An unexpected exception may carry provider text or a credential, so nothing of it is kept.
        failure = error instanceof PartFailed ? error : new PartFailed("provider_error", false);
      }
      if (!failure.retry || attempt >= RETRIES) throw failure;
      const wait = Math.max(failure.waitMs, 100 * 2 ** attempt);
      if (wait > LONGEST_WAIT || clock.now() + wait >= budget.deadline) throw failure;
      retries += 1;
      await clock.sleep(wait);
    }
  };

  const work = [...planned.parts];
  while (work.length > 0) {
    const part = must(work.shift(), "part_missing");
    try {
      const found = await fetchPart(part);
      if (found.length >= planned.limit) {
        // The provider has no cursor. A full page may be cut, so the part is halved until its rows fit.
        const middle = part.from + Math.floor((part.to - part.from) / shape.bucketMs / 2) * shape.bucketMs;
        if (middle === part.from) gaps.push({ ...part, reason: "row_limit" });
        else work.unshift({ from: part.from, to: middle }, { from: middle, to: part.to });
        continue;
      }
      for (const row of found) {
        const key = `${row.at}|${row.group ?? ""}`;
        const known = rows.get(key);
        if (known && JSON.stringify(known) !== JSON.stringify(row)) conflicts.add(row.at);
        rows.set(key, row);
      }
    } catch (error) {
      if (!(error instanceof PartFailed)) throw error;
      gaps.push({ ...part, reason: error.gap });
    }
  }
  for (const at of conflicts) gaps.push({ from: at, to: at + shape.bucketMs, reason: "conflicting_rows" });

  const now = clock.now();
  const blocked = (at: number): boolean => gaps.some((gap) => at >= gap.from && at < gap.to);
  const ordered = [...rows.values()].filter((row) => !blocked(row.at)).sort((a, b) => a.at - b.at || byText(a.group ?? "", b.group ?? ""));
  const seen = new Set(ordered.map((row) => row.at));
  const silent: Gap[] = [];
  for (let at = window.from; at < window.to; at += shape.bucketMs) {
    if (seen.has(at) || blocked(at)) continue;
    silent.push({ from: at, to: at + shape.bucketMs, reason: at + shape.bucketMs > now - TYPICAL_DELAY ? "not_yet_ingested" : "not_reported" });
  }
  const every = mergeGaps([...gaps, ...silent]);
  const expected = (window.to - window.from) / shape.bucketMs;

  const series = shape.fields.map((field, index): Series => {
    const points: Point[] = ordered.map((row) => ({
      from: row.at, to: row.at + shape.bucketMs, value: row.values[index] ?? null, group: row.group, sampleInterval: row.sampleInterval,
    }));
    const valued = points.filter((point) => point.value !== null);
    const covered = new Set(valued.map((point) => point.from)).size;
    const failure = gaps.find((gap) => gap.reason !== "not_yet_ingested" && gap.reason !== "expired_retention");
    return {
      ref, metric: field.metric, statistic: field.statistic, unit: field.unit, window, bucketMs: shape.bucketMs, points, gaps: every,
      coverageBps: Math.floor((covered * 10_000) / expected),
      sampling: valued.length === 0 || valued.some((p) => p.sampleInterval === null)
        ? "unknown" : valued.some((p) => must(p.sampleInterval, "interval") > 1) ? "sampled" : "exact",
      state: covered === 0 ? "unavailable" : covered === expected ? "complete" : "partial",
      reason: covered === 0 ? (failure?.reason ?? every[0]?.reason ?? "not_reported") : null,
      observedAt: now,
      newest: valued.length === 0 ? null : Math.max(...valued.map((point) => point.to)),
      source: { template: shape.id, digest: shape.digest },
    };
  });
  return { series, usage: { calls, bytes, retries } };
}

/** A shorter window of a series that was already read, so that one call serves several questions. */
export function slice(series: Series, window: Window): Series {
  if (window.from < series.window.from || window.to > series.window.to || window.from >= window.to) throw new SignalError("invalid", "slice_outside_window");
  if (window.from % series.bucketMs || window.to % series.bucketMs) throw new SignalError("invalid", "window_not_aligned");
  const points = series.points.filter((p) => p.from >= window.from && p.to <= window.to);
  const valued = points.filter((p) => p.value !== null);
  const covered = new Set(valued.map((p) => p.from)).size;
  const expected = (window.to - window.from) / series.bucketMs;
  const gaps = series.gaps.filter((g) => g.from < window.to && g.to > window.from).map((g) => ({ ...g, from: Math.max(g.from, window.from), to: Math.min(g.to, window.to) }));
  return {
    ...series, window, points, gaps,
    coverageBps: Math.floor((covered * 10_000) / expected),
    state: covered === 0 ? "unavailable" : covered === expected ? "complete" : "partial",
    reason: covered === 0 ? (series.reason ?? gaps[0]?.reason ?? "not_reported") : null,
    newest: valued.length ? Math.max(...valued.map((p) => p.to)) : null,
  };
}

/**
 * How many equally weighted rows would say as much as these (Kish). With one interval it is value / interval. A few rows
 * that stand for most of the traffic pull it down, so many exact rows cannot vouch for them.
 */
export function effectiveCount(items: readonly { readonly value: number; readonly interval: number }[]): number {
  const value = items.reduce((sum, item) => sum + item.value, 0);
  const squares = items.reduce((sum, item) => sum + item.value * item.interval, 0);
  return squares > 0 ? (value * value) / squares : 0;
}

export interface Total {
  /** Sum over what was reported. Null when nothing was. */
  readonly value: number | null;
  readonly missingBuckets: number;
  readonly estimate: boolean;
  /** Effective number of counted rows, from the provider's sample intervals. Null when one is unknown. */
  readonly counted: number | null;
}

export function total(series: Series, keep: (group: string | null) => boolean = () => true): Total {
  if (series.statistic !== "total") throw new SignalError("invalid", "statistic_cannot_be_summed");
  const reported = series.points.filter((point) => point.value !== null);
  const kept = reported.filter((point) => keep(point.group));
  const buckets = (series.window.to - series.window.from) / series.bucketMs;
  const known = new Set(reported.map((point) => point.from)).size;
  return {
    value: known === 0 ? null : kept.reduce((sum, point) => sum + must(point.value, "value"), 0),
    missingBuckets: series.state === "unavailable" ? buckets : buckets - known,
    estimate: series.sampling !== "exact",
    counted: kept.some((p) => p.sampleInterval === null) ? null
      : Math.floor(effectiveCount(kept.map((p) => ({ value: must(p.value, "value"), interval: must(p.sampleInterval, "interval") })))),
  };
}

/** Highest bucket value. For percentiles this bounds the percentile of the whole window from above. It is not that percentile. */
export function peak(series: Series): { readonly value: number; readonly at: number } | null {
  let best: { value: number; at: number } | null = null;
  for (const point of series.points) {
    if (point.value !== null && (best === null || point.value > best.value)) best = { value: point.value, at: point.from };
  }
  return best;
}

export function describe(series: Series): string {
  return `${series.ref} ${series.metric} ${stamp(series.window.from)}/${stamp(series.window.to)} ${series.state}`;
}
