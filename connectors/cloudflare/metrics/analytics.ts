/**
 * Resource use, queue backlog, database activity and the coverage of a whole set of services.
 *
 * Every number is a `Reading`: known, unknown or unavailable. A zero that was measured is known. "Unknown" means that the
 * source answered but does not settle the question. "Unavailable" means that nobody could read it. Neither is ever a zero.
 */
import type { Coverage } from "./coverage.ts";
import { MINUTE, SignalError, byText, must } from "./basics.ts";
import { peak, total, type Series } from "./query.ts";
import type { QueueReading, Unavailable } from "./readings.ts";
import { UNSUPPORTED } from "./templates.ts";

export type Reading<T> =
  | { readonly state: "known"; readonly value: T }
  | { readonly state: "unknown"; readonly reason: string }
  | { readonly state: "unavailable"; readonly reason: string };

export const known = <T>(value: T): Reading<T> => ({ state: "known", value });
export const unknown = (reason: string): Reading<never> => ({ state: "unknown", reason });
export const unavailable = (reason: string): Reading<never> => ({ state: "unavailable", reason });

/** A sum is known only when every bucket was reported. Otherwise it would be a lower bound that looks like a total. */
export function sumOf(series: Series | null): Reading<number> {
  if (!series) return unavailable("not_read");
  if (series.state === "unavailable") return unavailable(series.reason ?? "not_reported");
  const found = total(series);
  if (found.value === null) return unavailable("not_reported");
  return found.missingBuckets > 0 ? unknown("buckets_missing") : known(found.value);
}

const middle = (values: readonly number[]): number => {
  const sorted = [...values].sort((a, b) => a - b), half = sorted.length >> 1;
  return sorted.length % 2 ? must(sorted[half], "middle") : (must(sorted[half - 1], "middle") + must(sorted[half], "middle")) / 2;
};

const LEAST_POINTS = 6;

/** Median of the later half against the earlier half, in basis points. Few or missing points give no trend. */
export function trendBps(series: Series): Reading<number> {
  if (series.state === "unavailable") return unavailable(series.reason ?? "not_reported");
  const values = series.points.flatMap((p) => (p.value === null ? [] : [{ at: p.from, value: p.value }])).sort((a, b) => a.at - b.at);
  const centre = (series.window.from + series.window.to) / 2;
  const early = values.filter((v) => v.at < centre), late = values.filter((v) => v.at >= centre);
  if (early.length + late.length < LEAST_POINTS || early.length < 2 || late.length < 2) return unknown("too_few_points");
  const before = middle(early.map((v) => v.value));
  if (before === 0) return unknown("no_earlier_use");
  return known(Math.round((middle(late.map((v) => v.value)) / before - 1) * 10_000));
}

export interface ResourceUse {
  readonly ref: string;
  readonly metric: string;
  readonly unit: string;
  readonly peak: Reading<number>;
  readonly trendBps: Reading<number>;
  /** Peak as a share of the limit. Unknown without a limit from the owner or a plan document. */
  readonly usedBps: Reading<number>;
  readonly state: "ok" | "near_limit" | "at_limit" | "undetermined";
}

const NEAR_LIMIT_BPS = 8_000;

/** Use of processor time, wall time or memory. `limit` is null when no approved source gives one. */
export function resourceUse(series: Series, limit: number | null): ResourceUse {
  if (series.statistic === "total") throw new SignalError("invalid", "statistic_has_no_limit");
  if (limit !== null && !(limit > 0)) throw new SignalError("invalid", "limit_malformed");
  const top = peak(series);
  const found: Reading<number> = top ? known(top.value) : unavailable(series.reason ?? "not_reported");
  const used: Reading<number> = found.state !== "known" ? found : limit === null ? unknown("limit_unknown") : known(Math.round((found.value / limit) * 10_000));
  // A peak near the limit is certain even with gaps. "Ok" needs every bucket, because the peak may be in a gap.
  const state = used.state !== "known" ? "undetermined" : used.value >= 10_000 ? "at_limit" : used.value >= NEAR_LIMIT_BPS ? "near_limit" : series.state === "complete" ? "ok" : "undetermined";
  return { ref: series.ref, metric: `${series.metric}_${series.statistic}`, unit: series.unit, peak: found, trendBps: trendBps(series), usedBps: used, state };
}

export interface Backlog {
  readonly ref: string;
  readonly messages: Reading<number>;
  readonly oldestAgeMs: Reading<number>;
  readonly direction: Reading<"growing" | "steady" | "draining">;
  readonly messagesPerMinute: Reading<number>;
  /** Minutes until the queue is empty at this pace. Unknown while it is not draining. */
  readonly minutesToEmpty: Reading<number>;
  readonly state: "ok" | "backlog" | "undetermined";
}

export interface BacklogLimits {
  readonly messages: number;
  readonly ageMs: number;
}

/** `now` is the reading at this moment. `depth` is the series of the last period, which may be late or absent. */
export function backlogOf(now: QueueReading | Unavailable, depth: Series | null, limits: BacklogLimits): Backlog {
  const missing = "unavailable" in now ? unavailable(now.unavailable) : null;
  const messages = missing ?? known((now as QueueReading).backlogMessages);
  const age = (now as QueueReading).oldestAgeMs;
  // An empty queue has no oldest message. That is an answer, not a gap.
  const oldest = missing ?? (age === null ? unknown("queue_empty") : known(age));
  const points = (depth?.points ?? []).flatMap((p) => (p.value === null ? [] : [{ at: p.from, value: p.value }])).sort((a, b) => a.at - b.at);
  let rate: Reading<number>;
  if (!depth) rate = unavailable("not_read");
  else if (depth.state === "unavailable") rate = unavailable(depth.reason ?? "not_reported");
  else if (points.length < LEAST_POINTS) rate = unknown("too_few_points");
  else {
    const slopes: number[] = [];
    for (const [i, a] of points.entries()) for (const b of points.slice(i + 1)) slopes.push(((b.value - a.value) * MINUTE) / (b.at - a.at));
    rate = known(middle(slopes));
  }
  const level = Math.max(1, middle(points.length ? points.map((p) => p.value) : [1]));
  const direction: Reading<"growing" | "steady" | "draining"> = rate.state !== "known" ? rate
    : known(rate.value * 10 > level * 0.05 ? "growing" : rate.value * 10 < -level * 0.05 ? "draining" : "steady");
  const empty: Reading<number> = messages.state !== "known" ? messages : messages.value === 0 ? known(0) : direction.state !== "known" ? direction
    : direction.value !== "draining" || rate.state !== "known" ? unknown("not_draining") : known(Math.ceil(messages.value / -rate.value));
  const over = (messages.state === "known" && messages.value > limits.messages) || (oldest.state === "known" && oldest.value > limits.ageMs);
  return { ref: now.ref, messages, oldestAgeMs: oldest, direction, messagesPerMinute: rate, minutesToEmpty: empty, state: over ? "backlog" : missing ? "undetermined" : "ok" };
}

export interface DatabaseActivity {
  readonly ref: string;
  readonly queries: Reading<number>;
  readonly rowsRead: Reading<number>;
  readonly rowsWritten: Reading<number>;
  readonly rowsPerQuery: Reading<number>;
  /** No permitted route provides this, so it is always unavailable. */
  readonly errors: Reading<number>;
  /** There is no "healthy": without errors nobody can say that. `scan_growth` often means that an index is missing. */
  readonly finding: "scan_growth" | "no_finding" | "undetermined";
}

const SCAN_GROWTH = 3;

/** `usualRowsPerQuery` comes from an earlier period that a person accepted. Null means that there is none. */
export function databaseActivity(ref: string, queries: Series | null, read: Series | null, written: Series | null, usualRowsPerQuery: number | null): DatabaseActivity {
  for (const s of [queries, read, written]) if (s && s.ref !== ref) throw new SignalError("invalid", "series_of_other_resource");
  const asked = sumOf(queries), rows = sumOf(read);
  const each: Reading<number> = asked.state !== "known" ? asked : rows.state !== "known" ? rows : asked.value === 0 ? unknown("no_queries") : known(rows.value / asked.value);
  const finding = each.state !== "known" || usualRowsPerQuery === null ? "undetermined" : each.value > usualRowsPerQuery * SCAN_GROWTH ? "scan_growth" : "no_finding";
  return { ref, queries: asked, rowsRead: rows, rowsWritten: sumOf(written), rowsPerQuery: each, errors: unavailable(UNSUPPORTED.db_errors ?? "not_supported"), finding };
}

export interface FleetCoverage {
  readonly expected: number;
  readonly sufficient: number;
  readonly limited: number;
  readonly none: number;
  /** Expected services without any coverage record. Nobody even tried to read them. */
  readonly notObserved: readonly string[];
  /** Records of services that nobody declared. */
  readonly notExpected: readonly string[];
  readonly healthClaimsBps: Reading<number>;
  readonly notes: Readonly<Record<string, number>>;
}

/** Coverage of all declared services. The declared list is the base, so a forgotten service lowers the share. */
export function fleetCoverage(expected: readonly string[], found: readonly Coverage[]): FleetCoverage {
  const declared = new Set(expected), mine = found.filter((c) => declared.has(c.ref)), seen = new Set(mine.map((c) => c.ref));
  if (seen.size !== mine.length) throw new SignalError("conflict", "coverage_repeated");
  const notes: Record<string, number> = {};
  for (const c of mine) for (const kind of new Set(c.notes.map((n) => n.indicator))) notes[kind] = (notes[kind] ?? 0) + 1;
  const count = (state: Coverage["state"]): number => mine.filter((c) => c.state === state).length;
  return {
    expected: declared.size, sufficient: count("sufficient"), limited: count("limited"), none: count("none"),
    notObserved: [...declared].filter((ref) => !seen.has(ref)).sort(byText), notExpected: found.filter((c) => !declared.has(c.ref)).map((c) => c.ref).sort(byText),
    healthClaimsBps: declared.size === 0 ? unknown("nothing_declared") : known(Math.floor((mine.filter((c) => c.healthClaim === "supported").length * 10_000) / declared.size)),
    notes,
  };
}
