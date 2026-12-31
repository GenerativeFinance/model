import assert from "node:assert/strict";
import { test } from "node:test";
import { HOUR, MINUTE, SignalError } from "../../metrics/basics.ts";
import { assessHealth, shareInterval, type HealthInput, type HealthPolicy } from "../../metrics/health.ts";
import type { Point, Series } from "../../metrics/query.ts";
import { NOW } from "./world.ts";

const FIVE = 5 * MINUTE, window = { from: NOW - 35 * MINUTE, to: NOW - FIVE };
const series = (metric: Series["metric"], values: readonly (number | null)[], change: Partial<Series> = {}, interval = 1): Series => {
  const points = values.flatMap((value, i): Point[] => (value === null ? [] : [{ from: window.from + i * FIVE, to: window.from + (i + 1) * FIVE, value, group: null, sampleInterval: interval }]));
  return {
    ref: "worker-a", metric, statistic: "total", unit: "count", window, bucketMs: FIVE, points, gaps: [], coverageBps: Math.floor((points.length * 10_000) / values.length),
    sampling: interval === 1 ? "exact" : "sampled", state: points.length === values.length ? "complete" : points.length ? "partial" : "unavailable", reason: null,
    observedAt: NOW, newest: points.length ? points.at(-1)!.to : null, source: null, ...change,
  };
};
const flat = (value: number): number[] => [value, value, value, value, value, value];
const policy = (change: Partial<HealthPolicy> = {}): HealthPolicy => ({
  id: "p", ref: "worker-a", availability: { targetBps: 9_900, unavailableErrorBps: 5_000, minimumRequests: 100 }, latency: null, errorBudget: null,
  dependencies: [], freshnessMs: 15 * MINUTE, minimumCoverageBps: 8_000, queue: null, release: null, bindings: [], ...change,
});
const input = (change: Partial<HealthInput> = {}): HealthInput => ({
  now: NOW, requests: series("requests", flat(1_000)), errors: series("errors", flat(0)), status: null, latency: null, budgetRequests: null, budgetErrors: null,
  probe: { checkId: "ready", observedAt: NOW - MINUTE, status: 200, ready: true, version: "v1" }, queue: null, deployment: null, review: null, bindings: null, dependencies: new Map(), ...change,
});
const state = (p: Partial<HealthPolicy>, i: Partial<HealthInput>): [string, readonly string[]] => { const v = assessHealth(policy(p), input(i)); return [v.state, v.reasons]; };

test("healthy needs every check, and each check has evidence", () => {
  const verdict = assessHealth(policy(), input());
  assert.equal(verdict.state, "healthy");
  assert.ok(verdict.checks.every((c) => Object.keys(c.evidence).length > 0));
  assert.deepEqual(assessHealth(policy(), input()), verdict);
});

test("missing telemetry is unknown and never healthy", () => {
  const none = [null, null, null, null, null, null];
  assert.deepEqual(state({}, { requests: series("requests", none), errors: series("errors", none) })[0], "unknown");
  assert.equal(state({}, { requests: null, errors: null })[0], "unknown");
  assert.equal(state({}, { probe: null })[0], "unknown");
  assert.equal(state({}, { requests: series("requests", [1000, 1000, null, null, null, 1000]), errors: series("errors", [0, 0, null, null, null, 0]) })[0], "unknown");
  assert.deepEqual(state({}, { now: NOW + HOUR, probe: { checkId: "ready", observedAt: NOW + HOUR, status: 200, ready: true, version: null } }), ["unknown", ["freshness:telemetry_late"]]);
});

test("error shares give degraded and unavailable at the limits", () => {
  assert.equal(state({}, { errors: series("errors", flat(10)) })[0], "healthy");
  assert.deepEqual(state({}, { errors: series("errors", flat(11)) }), ["degraded", ["availability:error_share_above_target"]]);
  assert.equal(state({}, { errors: series("errors", flat(500)) })[0], "unavailable");
  // Known errors count even when part of the window is missing.
  assert.equal(state({}, { requests: series("requests", [1000, null, null, null, null, null]), errors: series("errors", [600, null, null, null, null, null]) })[0], "unavailable");
});

test("unmatched or contradictory counters cannot establish health or an outage", () => {
  const lagging = { errors: series("errors", [0, 0, 0, 0, 0, null]) };
  assert.deepEqual(state({}, lagging), ["unknown", ["availability:signals_not_aligned"]]);
  const impossible = { errors: series("errors", [1_001, 0, 0, 0, 0, 0]) };
  assert.deepEqual(state({}, impossible), ["unknown", ["availability:conflicting_counts"]]);
});

test("a small sample proves neither trouble nor health", () => {
  const of = (requests: number, errors: number, interval: number) => state({}, { requests: series("requests", flat(requests), {}, interval), errors: series("errors", flat(errors), {}, interval) });
  assert.deepEqual(of(1_000, 20, 1_000), ["unknown", ["availability:sample_cannot_confirm_errors"]]);
  assert.deepEqual(of(1_000, 0, 1_000), ["unknown", ["availability:sample_cannot_confirm_target"]]);
  assert.equal(of(100_000, 5_000, 10)[0], "degraded");
  assert.equal(of(100_000, 0, 10)[0], "healthy");
  const { low, high } = shareInterval(5, 100);
  assert.ok(low > 210 && low < 220 && high > 1_110 && high < 1_120); // Wilson 95 %: 2.15 % to 11.18 %.
  assert.equal(state({}, { requests: series("requests", flat(5)), errors: series("errors", flat(5)) })[1][0], "availability:too_few_requests");
});

test("a service without traffic is judged by its endpoint", () => {
  const quiet = { requests: series("requests", flat(0)), errors: series("errors", flat(0)) };
  assert.equal(state({}, quiet)[0], "healthy");
  assert.equal(state({}, { ...quiet, probe: null })[0], "unknown");
});

test("HTTP 200 hides neither a missing binding, nor a not-ready service, nor a private dependency", () => {
  const bindings = { bindings: [{ name: "DB", ref: "db-a" }] };
  const seen = (found: { name: string; ref: string | null }[]) => ({ bindings: { observedAt: NOW, bindings: found } });
  assert.equal(state(bindings, seen([{ name: "DB", ref: "db-a" }]))[0], "healthy");
  assert.deepEqual(state(bindings, seen([])), ["configuration_mismatch", ["bindings:required_binding_missing"]]);
  assert.deepEqual(state(bindings, seen([{ name: "DB", ref: "db-b" }])), ["configuration_mismatch", ["bindings:binding_points_elsewhere"]]);
  assert.equal(state(bindings, { bindings: null })[0], "unknown");
  assert.equal(state({}, { probe: { checkId: "ready", observedAt: NOW, status: 200, ready: false, version: null } })[0], "degraded");
  const dependencies = [{ ref: "bank-a", required: true }];
  assert.equal(state({ dependencies }, { dependencies: new Map([["bank-a", "unavailable"]]) })[0], "unavailable");
  assert.equal(state({ dependencies: [{ ref: "bank-a", required: false }] }, { dependencies: new Map([["bank-a", "unavailable"]]) })[0], "degraded");
  assert.equal(state({ dependencies }, {})[0], "unknown");
});

test("the active version decides, not the wish", () => {
  const release = { version: "v2" };
  const deployed = (...versions: { version: string; shareBps: number }[]) => ({ deployment: { ref: "worker-a", observedAt: NOW, deployments: [{ at: NOW - HOUR, versions }] } });
  const all = { version: "v2", shareBps: 10_000 };
  assert.deepEqual(state({ release }, deployed(all)), ["configuration_mismatch", ["release:endpoint_reports_other_version"]]);
  assert.equal(state({ release }, { ...deployed(all), probe: { checkId: "r", observedAt: NOW, status: 200, ready: true, version: "v2" } })[0], "healthy");
  assert.equal(state({ release }, deployed({ version: "v1", shareBps: 10_000 }))[0], "configuration_mismatch");
  assert.equal(state({ release }, deployed({ version: "v1", shareBps: 9_000 }, { version: "v2", shareBps: 1_000 }))[0], "healthy");
  assert.equal(state({ release }, {})[0], "unknown");
});

test("queue, latency and error budget limits", () => {
  const queue = { ref: "queue-a", maxMessages: 100, maxAgeMs: MINUTE };
  const reading = (backlogMessages: number, oldestAgeMs: number | null, observedAt = NOW) => ({ queue: { ref: "queue-a", observedAt, backlogMessages, backlogBytes: 1, oldestAgeMs } });
  assert.equal(state({ queue }, reading(100, MINUTE))[0], "healthy");
  assert.deepEqual(state({ queue }, reading(101, 1))[1], ["queue:backlog_above_limit"]);
  assert.deepEqual(state({ queue }, reading(5, MINUTE + 1))[1], ["queue:messages_too_old"]);
  assert.deepEqual(state({ queue }, reading(5, 1, NOW - HOUR)), ["unknown", ["queue:reading_stale"]]);
  assert.equal(state({ queue }, {})[0], "unknown");
  const latency = { p99Max: 50, unit: "microseconds", toleratedBuckets: 1 } as const;
  const duration = (values: (number | null)[]) => ({ latency: series("duration", values, { statistic: "p99", unit: "microseconds" }) });
  assert.equal(state({ latency }, duration([51, 1, 1, 1, 1, 1]))[0], "healthy");
  assert.equal(state({ latency }, duration([51, 51, 1, 1, 1, 1]))[0], "degraded");
  assert.throws(() => state({ latency }, { latency: { ...duration([1, 1, 1, 1, 1, 1]).latency, metric: "cpu_time" } }),
    (error) => error instanceof SignalError && error.reason === "latency_series_mismatch");
  const errorBudget = { usedMaxBps: 8_000 };
  const spent = (errors: number) => ({ budgetRequests: series("requests", flat(1_000)), budgetErrors: series("errors", flat(errors)) });
  assert.equal(state({ errorBudget }, spent(8))[0], "healthy");
  assert.deepEqual(state({ errorBudget }, spent(9))[1], ["error_budget:budget_used"]);
});

test("a policy that cannot fail is refused", () => {
  for (const change of [{ minimumCoverageBps: 0 }, { availability: { targetBps: 9_900, unavailableErrorBps: 50, minimumRequests: 1 } }, { freshnessMs: 0 }, { dependencies: [{ ref: "worker-a", required: true }] }]) {
    assert.throws(() => assessHealth(policy(change), input()), (e) => e instanceof SignalError && e.reason === "health_policy_malformed");
  }
});

test("an old answer of the endpoint is not a current one", () => {
  const probe = { checkId: "ready", observedAt: NOW - HOUR, status: 200, ready: true, version: null };
  assert.deepEqual(state({}, { probe }), ["unknown", ["probe:probe_stale"]]);
});
