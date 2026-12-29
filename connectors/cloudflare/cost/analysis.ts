import { DAY, HOUR, SignalError, closed, count, record, requireWindow, type Window } from "../metrics/basics.ts";
import type { AllocationRule, CostReport } from "./charges.ts";
import { fromMicro, plus, scale, type Money } from "./money.ts";

export type UnitCost =
  | { readonly state: "known"; readonly value: Money; readonly count: number; readonly basis: CostReport["mode"] }
  | { readonly state: "unavailable"; readonly reason: "nothing_completed" | "cost_incomplete" | "scorecard_unavailable" };

export function costPerOperation(report: CostReport, completed: number): UnitCost {
  if (count(completed) === 0) return { state: "unavailable", reason: "nothing_completed" };
  if (report.total === null) return { state: "unavailable", reason: "cost_incomplete" };
  return { state: "known", value: scale(report.total, 1, completed), count: completed, basis: report.mode };
}

/**
 * Cost of the assistant and of the cloud, for each task that a person accepted. It reads `gefi.model.ops-scorecard.v1`
 * (model pull request 90), in which failed tries are part of the cost and an accepted task counts once.
 */
export function costPerAcceptedTask(report: CostReport, scorecard: unknown): UnitCost {
  if (scorecard === null) return { state: "unavailable", reason: "scorecard_unavailable" };
  const card = closed(scorecard, ["contract", "integration", "events", "first_seq", "head", "rates_digest", "rows", "cost_per_accepted_task", "unit_cost_unavailable"]);
  if (card["contract"] !== "gefi.model.ops-scorecard.v1" || !Array.isArray(card["rows"])) throw new SignalError("invalid", "scorecard_malformed");
  const whole = card["rows"].map((row) => record(row)).find((row) => row["dimension"] === "all");
  if (!whole) throw new SignalError("invalid", "scorecard_malformed");
  const accepted = count(whole["accepted_tasks"]);
  if (accepted === 0) return { state: "unavailable", reason: "nothing_completed" };
  const micro = record(whole["cost"])["microusd"];
  if (micro === null || report.total === null) return { state: "unavailable", reason: "cost_incomplete" };
  return { state: "known", value: scale(plus(report.total, fromMicro(count(micro), "USD")), 1, accepted), count: accepted, basis: report.mode };
}

export interface Sample {
  readonly at: number;
  /** Null for a bucket that is missing or not complete yet. */
  readonly value: number | null;
}

export interface AnomalyRule {
  readonly seasonMs: number;
  readonly minimumBaselines: number;
  /** Times the baseline, in hundredths: 300 is three times. */
  readonly ratioPercent: number;
  readonly minimumIncrease: number;
  readonly bucketMs: number;
}

export interface Anomaly extends Window {
  readonly value: number;
  readonly baseline: number;
  readonly baselines: number;
  readonly buckets: number;
}

const middle = (values: readonly number[]): number => {
  const sorted = [...values].sort((a, b) => a - b), half = sorted.length >> 1;
  return sorted.length % 2 ? (sorted[half] ?? 0) : ((sorted[half - 1] ?? 0) + (sorted[half] ?? 0)) / 2;
};

function orderedSamples(samples: readonly Sample[]): Sample[] {
  const ordered = [...samples].sort((a, b) => a.at - b.at);
  if (ordered.some((sample, index) => index > 0 && sample.at === ordered[index - 1]!.at)) throw new SignalError("conflict", "sample_repeated");
  if (ordered.some(({ at, value }) => !Number.isSafeInteger(at) || (value !== null && (!Number.isFinite(value) || value < 0)))) {
    throw new SignalError("invalid", "sample_malformed");
  }
  return ordered;
}

/**
 * Compares each bucket with the same time of earlier seasons. Missing periods never enter the baseline.
 * Index by seasonal position so sparse data does not require walking every interval between observations.
 */
export function anomalies(samples: readonly Sample[], rule: AnomalyRule, window: Window): { readonly found: readonly Anomaly[]; readonly undecided: number } {
  requireWindow(window, Infinity);
  if (![rule.seasonMs, rule.bucketMs, rule.minimumBaselines, rule.ratioPercent].every(Number.isSafeInteger) ||
    rule.minimumBaselines < 1 || rule.ratioPercent <= 100 || rule.bucketMs < 1 || rule.seasonMs < 1 ||
    rule.seasonMs % rule.bucketMs || (window.to - window.from) % rule.bucketMs ||
    !Number.isFinite(rule.minimumIncrease) || rule.minimumIncrease < 0) throw new SignalError("invalid", "anomaly_rule_malformed");
  const history = new Map<number, number[]>();
  const found: Anomaly[] = [];
  let undecided = (window.to - window.from) / rule.bucketMs;
  for (const { at, value } of orderedSamples(samples)) {
    if (at >= window.to) break;
    if (value === null || (at - window.from) % rule.bucketMs !== 0) continue;
    const remainder = at % rule.seasonMs, phase = remainder < 0 ? remainder + rule.seasonMs : remainder;
    const past = history.get(phase) ?? [];
    if (at >= window.from && past.length >= rule.minimumBaselines) {
      undecided -= 1;
      const baseline = middle(past);
      if (value * 100 >= baseline * rule.ratioPercent && value - baseline >= rule.minimumIncrease) {
        const last = found.at(-1);
        if (last && last.to === at) found[found.length - 1] = { ...last, to: at + rule.bucketMs, buckets: last.buckets + 1, value: Math.max(last.value, value), baseline: Math.max(last.baseline, baseline) };
        else found.push({ from: at, to: at + rule.bucketMs, value, baseline, baselines: past.length, buckets: 1 });
      }
    }
    past.push(value);
    history.set(phase, past);
  }
  return { found, undecided };
}

export type Forecast =
  | { readonly state: "known"; readonly method: "median_day"; readonly low: number; readonly expected: number; readonly high: number; readonly days: number; readonly backtestErrorPercent: number }
  | { readonly state: "unavailable"; readonly reason: "too_few_complete_days" };

const LEAST_DAYS = 7;

/** Usage over the next `days`, from complete days only. The range is what the past days showed, not a promise. */
export function forecast(daily: readonly Sample[], days: number): Forecast {
  const values = orderedSamples(daily).flatMap((d) => (d.value === null ? [] : [d.value]));
  if (values.length < LEAST_DAYS) return { state: "unavailable", reason: "too_few_complete_days" };
  const sorted = [...values].sort((a, b) => a - b);
  const pick = (share: number): number => sorted[Math.min(sorted.length - 1, Math.floor(share * sorted.length))] ?? 0;
  const held = values.slice(-3), known = values.slice(0, -3), actual = held.reduce((a, b) => a + b, 0);
  const error = actual === 0 ? 0 : Math.round((Math.abs(middle(known) * 3 - actual) / actual) * 100);
  return { state: "known", method: "median_day", low: pick(0.1) * days, expected: middle(values) * days, high: pick(0.9) * days, days, backtestErrorPercent: error };
}

export type Capacity =
  | { readonly state: "known"; readonly usedBps: number; readonly growthPerDay: number; readonly daysLeft: number | null }
  | { readonly state: "unavailable"; readonly reason: "limit_unknown" | "too_few_complete_days" };

/** Days until a limit is reached at the median growth of the past days. Null when usage is not growing. */
export function capacity(daily: readonly Sample[], limit: number | null): Capacity {
  if (limit === null || limit <= 0) return { state: "unavailable", reason: "limit_unknown" };
  const known = orderedSamples(daily).flatMap((d) => (d.value === null ? [] : [{ at: d.at, value: d.value }]));
  const last = known.at(-1);
  if (known.length < LEAST_DAYS || !last) return { state: "unavailable", reason: "too_few_complete_days" };
  const slopes: number[] = [];
  for (const [i, a] of known.entries()) for (const b of known.slice(i + 1)) slopes.push(((b.value - a.value) * DAY) / (b.at - a.at));
  const growth = middle(slopes);
  const usedBps = Math.round((last.value / limit) * 10_000);
  return { state: "known", usedBps, growthPerDay: growth, daysLeft: last.value >= limit ? 0 : growth <= 0 ? null : Math.floor((limit - last.value) / growth) };
}

export const HOURLY: AnomalyRule = Object.freeze({ seasonMs: DAY, minimumBaselines: 5, ratioPercent: 300, minimumIncrease: 1_000, bucketMs: HOUR });

export type SharedRule =
  | { readonly state: "known"; readonly rule: AllocationRule }
  | { readonly state: "unavailable"; readonly reason: "usage_not_measured" | "nothing_used" | "no_projects"; readonly projects: readonly string[] };

/**
 * A rule for a shared bill from measured use. One project without a measurement blocks it: leaving that project out would
 * move its cost to the others. A measured zero is fine and pays nothing.
 */
export function ruleFromUsage(id: string, service: string, used: ReadonlyMap<string, number | null>): SharedRule {
  if (used.size === 0) return { state: "unavailable", reason: "no_projects", projects: [] };
  const open = [...used].filter(([, value]) => value === null).map(([name]) => name).sort();
  if (open.length) return { state: "unavailable", reason: "usage_not_measured", projects: open };
  const weights = new Map([...used].map(([name, value]) => [name, count(value)]));
  if ([...weights.values()].every((w) => w === 0)) return { state: "unavailable", reason: "nothing_used", projects: [...weights.keys()].sort() };
  return { state: "known", rule: { id, service, weights } };
}
