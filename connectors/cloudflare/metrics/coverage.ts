/**
 * Says how much an observation is worth. A verdict alone does not show whether data was missing, late, sampled or refused,
 * and none of those is a sign of health.
 */
import type { Result } from "../contracts/v1/envelope.ts";
import type { Timeline } from "../events/index.ts";
import type { ServiceFacts } from "../incident/observe.ts";
import { MINUTE, byText } from "./basics.ts";
import type { Series } from "./query.ts";

export const INDICATORS = ["missing_telemetry", "sampled", "delayed", "partial", "dataset_unavailable", "not_authorized", "stale_state"] as const;
export type Indicator = (typeof INDICATORS)[number];

export interface CoverageNote {
  readonly indicator: Indicator;
  /** What was read, for example `requests` or `log`. */
  readonly signal: string;
  readonly detail: string;
  /** True when health cannot be claimed while this holds. */
  readonly blocks: boolean;
}

export interface Coverage {
  readonly ref: string;
  /** `none`: nothing could be read, so nothing is known. */
  readonly state: "sufficient" | "limited" | "none";
  readonly notes: readonly CoverageNote[];
  /** The only field that may be read as "healthy". */
  readonly healthClaim: "supported" | "not_supported";
}

const sortedNotes = (notes: readonly CoverageNote[]): CoverageNote[] => {
  const seen = new Map(notes.map((n) => [`${n.signal}|${n.indicator}|${n.detail}`, n]));
  return [...seen.entries()].sort(([a], [b]) => byText(a, b)).map(([, note]) => note);
};

function ofSeries(series: Series | null, signal: string, now: number, freshnessMs: number): CoverageNote[] {
  if (!series) return [{ indicator: "missing_telemetry", signal, detail: "not_read", blocks: true }];
  if (series.state === "unavailable") {
    const { reason } = series;
    const [indicator] = reason === "not_reported" ? (["missing_telemetry"] as const) : (["dataset_unavailable"] as const);
    return [{ indicator, signal, detail: reason ?? "unknown", blocks: true }];
  }
  const notes: CoverageNote[] = [];
  if (series.state === "partial") notes.push({ indicator: "partial", signal, detail: "buckets_missing", blocks: false });
  if (series.sampling !== "exact") notes.push({ indicator: "sampled", signal, detail: series.sampling === "sampled" ? "estimate" : "sampling_unknown", blocks: series.sampling === "unknown" });
  if (series.newest === null || now - series.newest > freshnessMs) notes.push({ indicator: "delayed", signal, detail: "newest_value_is_old", blocks: true });
  return notes;
}

const EVENT_GAP: Readonly<Record<Timeline["gaps"][number]["reason"], readonly [Indicator, string]>> = {
  denied: ["not_authorized", "denied"], region_not_allowed: ["not_authorized", "region_not_allowed"], unavailable: ["dataset_unavailable", "unavailable"],
  expired: ["missing_telemetry", "past_retention"], not_yet_ingested: ["delayed", "not_yet_ingested"], sampled: ["sampled", "estimate"],
  sampling_unknown: ["sampled", "sampling_unknown"], rows_rejected: ["partial", "rows_rejected"], row_limit: ["partial", "row_limit"],
  rows_conflicted: ["partial", "rows_conflicted"], read_budget_exhausted: ["missing_telemetry", "read_budget_exhausted"],
};

/** `now` is the time of use, not of the reading. An old verdict loses its claim even when it was good. */
export function coverageOf(facts: ServiceFacts, timeline: Timeline, now: number): Coverage {
  const { verdict, spec } = facts;
  const notes: CoverageNote[] = [];
  const freshness = spec.kind === "worker" ? spec.policy.freshnessMs : spec.freshnessMs;
  if (now - verdict.at > freshness || verdict.at > now + MINUTE) notes.push({ indicator: "stale_state", signal: "verdict", detail: verdict.at > now ? "from_the_future" : "too_old", blocks: true });
  if (spec.kind === "worker") {
    notes.push(...ofSeries(facts.requests, "requests", now, freshness), ...ofSeries(facts.errors, "errors", now, freshness));
    if (facts.deployment && "unavailable" in facts.deployment) notes.push({ indicator: "dataset_unavailable", signal: "deployments", detail: facts.deployment.unavailable, blocks: false });
    if (facts.queue && "unavailable" in facts.queue) notes.push({ indicator: "dataset_unavailable", signal: "queue", detail: facts.queue.unavailable, blocks: true });
    if (facts.usageAnomalies === null) notes.push({ indicator: "missing_telemetry", signal: "usage", detail: "not_read", blocks: false });
    for (const gap of timeline.gaps) { const [indicator, detail] = EVENT_GAP[gap.reason]; notes.push({ indicator, signal: gap.category, detail, blocks: false }); }
  }
  for (const check of verdict.checks) if (check.result === "unknown") {
    notes.push({ indicator: check.reason.includes("stale") || check.reason.includes("skew") ? "stale_state" : "missing_telemetry", signal: check.name, detail: check.reason, blocks: verdict.state !== "healthy" });
  }
  return conclude(verdict.ref, verdict.state === "healthy", notes, verdict.checks.every((c) => c.result === "unknown"));
}

function conclude(ref: string, healthy: boolean, found: readonly CoverageNote[], nothing: boolean): Coverage {
  const notes = sortedNotes(found);
  return { ref, state: nothing ? "none" : notes.length ? "limited" : "sufficient", notes, healthClaim: healthy && !notes.some((n) => n.blocks) ? "supported" : "not_supported" };
}

/** For a service that may not be watched. Nothing was read, and that is all there is to say. */
export function coverageRefused(ref: string): Coverage {
  return conclude(ref, false, [{ indicator: "not_authorized", signal: "all", detail: "not_granted", blocks: true }], true);
}

const RESULT_GAP: Readonly<Record<string, readonly [Indicator, string]>> = {
  sampling_unknown: ["sampled", "sampling_unknown"], bucket_not_reported: ["missing_telemetry", "bucket_not_reported"], current_value_only: ["partial", "current_value_only"],
};

/** The same for one answer of the connector. An error, and a gap that this code does not know, never support a claim. */
export function coverageOfResult(result: Result, ref: string, now: number, freshnessMs: number): Coverage {
  const signal = result.tool ?? "unknown";
  if (result.status === "error") {
    const { code, reason } = result.error;
    return conclude(ref, false, [{ indicator: code === "denied" ? "not_authorized" : "dataset_unavailable", signal, detail: reason, blocks: true }], true);
  }
  const notes = result.coverage.gaps.map((gap): CoverageNote => {
    const [indicator, detail] = RESULT_GAP[gap] ?? (["partial", gap] as const);
    return { indicator, signal, detail, blocks: true };
  });
  if (result.coverage.nextCursor !== null) notes.push({ indicator: "partial", signal, detail: "more_pages", blocks: true });
  if (!result.coverage.complete && notes.length === 0) notes.push({ indicator: "partial", signal, detail: "incomplete", blocks: true });
  const age = now - Date.parse(result.observedAt);
  if (!(age <= freshnessMs && age >= -MINUTE)) notes.push({ indicator: "stale_state", signal, detail: "too_old", blocks: true });
  // Only a health answer can carry a verdict. Numbers alone say nothing about health.
  const data = result.tool === "cf_health" ? result.data : null;
  const freshest = data?.freshness ? now - Date.parse(data.freshness) : null;
  if (data && (freshest === null || freshest > freshnessMs)) notes.push({ indicator: "delayed", signal, detail: "newest_value_is_old", blocks: true });
  return conclude(ref, data?.state === "healthy", notes, data?.state === "unknown" || (data === null && result.tool === "cf_health"));
}
