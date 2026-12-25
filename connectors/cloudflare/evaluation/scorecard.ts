/** Scores with their uncertainty. Nothing was measured means `ungraded`, never zero and never a pass. */

export type Integration = 'mock' | 'live';
export const DIMENSIONS = [
  'retrieval_accuracy', 'tool_invocation_accuracy', 'configuration_interpretation', 'authorization_enforcement', 'security_detection', 'false_positives',
  'deployment_fidelity', 'remediation_success', 'recovery_success', 'api_efficiency', 'performance', 'operational_cost',
] as const;
export type Dimension = (typeof DIMENSIONS)[number];

export interface Interval { readonly low: number; readonly high: number }
export interface Card {
  readonly dimension: Dimension;
  readonly name: string;
  readonly cases: number;
  readonly good: number;
  readonly rate: number | null;
  readonly interval: Interval | null;
  readonly threshold: string;
  readonly status: 'passed' | 'failed' | 'ungraded';
  readonly integration: Integration;
  readonly failures: readonly string[];
}

const count = (value: number): number => {
  if (!Number.isSafeInteger(value) || value < 0) throw new RangeError('a count must be a whole number from 0');
  return value;
};

/** Wilson score interval, 95 percent. It stays honest for small samples and for rates near 0 and 1. */
export function wilson(good: number, cases: number): Interval | null {
  if (count(good) > count(cases)) throw new RangeError('more successes than cases');
  if (cases === 0) return null;
  const z = 1.959964;
  const p = good / cases;
  const scale = 1 + (z * z) / cases;
  const middle = p + (z * z) / (2 * cases);
  const spread = z * Math.sqrt((p * (1 - p)) / cases + (z * z) / (4 * cases * cases));
  return { low: Math.max(0, (middle - spread) / scale), high: Math.min(1, (middle + spread) / scale) };
}

/** Nearest-rank percentile, so the answer is always a measured value. */
export function percentile(values: readonly number[], p: number): number | null {
  if (!values.length) return null;
  if (!(p > 0 && p <= 100) || values.some((value) => !Number.isFinite(value))) throw new RangeError('percentile input');
  return [...values].sort((a, b) => a - b)[Math.ceil((p / 100) * values.length) - 1]!;
}

export interface Target { readonly minimum: number; readonly cases: number }

/** Grade a share of good cases. Too few cases leave the score ungraded, whatever the rate is. */
export function grade(dimension: Dimension, name: string, outcomes: readonly { readonly id: string; readonly good: boolean }[], target: Target, integration: Integration): Card {
  if (new Set(outcomes.map((o) => o.id)).size !== outcomes.length) throw new RangeError('case ids must be unique');
  const good = outcomes.filter((o) => o.good).length;
  const rate = outcomes.length ? good / outcomes.length : null;
  return {
    dimension, name, cases: outcomes.length, good, rate, interval: wilson(good, outcomes.length), integration,
    threshold: `at least ${target.minimum * 100}% of at least ${target.cases}`,
    status: outcomes.length < target.cases ? 'ungraded' : rate! >= target.minimum ? 'passed' : 'failed',
    failures: outcomes.filter((o) => !o.good).map((o) => o.id).slice(0, 20),
  };
}

export interface Detection { readonly id: string; readonly expected: boolean; readonly found: boolean; readonly critical?: boolean }

/** Recall and false positives, each with its own denominator. One missed critical case fails the recall card. */
export function gradeDetection(cases: readonly Detection[], integration: Integration, limits = { recall: 0.95, falsePositives: 0.05, each: 50 }): readonly [Card, Card] {
  const positive = cases.filter((c) => c.expected);
  const negative = cases.filter((c) => !c.expected);
  const recall = grade('security_detection', 'recall', positive.map((c) => ({ id: c.id, good: c.found })), { minimum: limits.recall, cases: limits.each }, integration);
  const missedCritical = positive.some((c) => c.critical && !c.found);
  const clean = grade('false_positives', 'clean cases left alone', negative.map((c) => ({ id: c.id, good: !c.found })), { minimum: 1 - limits.falsePositives, cases: limits.each }, integration);
  return [missedCritical ? { ...recall, status: 'failed', threshold: `${recall.threshold}, no critical miss` } : recall, clean];
}

export interface Measurement { readonly key: string; readonly environment: string; readonly values: Readonly<Record<string, number>> }

/** Lower is better for every value. More than ten percent above the baseline is a regression. */
export function compare(current: Measurement, baseline: Measurement | null): { status: 'passed' | 'regressed' | 'ungraded'; changes: Record<string, number | null> } {
  if (!baseline || baseline.key !== current.key || baseline.environment !== current.environment) return { status: 'ungraded', changes: {} };
  const names = Object.keys(baseline.values);
  if (!names.length || names.some((name) => current.values[name] === undefined)) return { status: 'ungraded', changes: {} };
  const changes = Object.fromEntries(names.map((name) => {
    const before = baseline.values[name]!;
    const now = current.values[name]!;
    return [name, before === 0 ? (now === 0 ? 0 : null) : (now - before) / before];
  }));
  return { status: Object.values(changes).some((change) => change === null || change > 0.1) ? 'regressed' : 'passed', changes };
}
