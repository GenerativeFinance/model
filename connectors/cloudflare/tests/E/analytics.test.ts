import assert from "node:assert/strict";
import { test } from "node:test";
import { HOUR, MINUTE, SignalError } from "../../metrics/basics.ts";
import { backlogOf, databaseActivity, fleetCoverage, resourceUse, sumOf, trendBps } from "../../metrics/analytics.ts";
import type { Coverage } from "../../metrics/coverage.ts";
import type { Series } from "../../metrics/query.ts";
import type { Metric, Statistic } from "../../metrics/templates.ts";
import { ruleFromUsage } from "../../cost/analysis.ts";
import { estimate, type RateCard } from "../../cost/charges.ts";
import { money, text } from "../../cost/money.ts";
import { deploymentImpact } from "../../incident/impact.ts";
import type { ServiceFacts } from "../../incident/observe.ts";
import { look } from "./evaluate.ts";
import { NOW, World, scope, type CaseSpec, type Fault } from "./world.ts";
import { reliability } from "./reliability.ts";

const reason = (wanted: string) => (e: unknown): boolean => e instanceof SignalError && e.reason === wanted;
const from = NOW - HOUR;
function series(values: readonly (number | null)[], change: Partial<Series> & { metric?: Metric; statistic?: Statistic } = {}): Series {
  const step = 5 * MINUTE, seen = values.filter((v) => v !== null).length;
  return {
    ref: "db-a", metric: "cpu_time", statistic: "p99", unit: "count", window: { from, to: from + values.length * step }, bucketMs: step, gaps: [], coverageBps: 0, sampling: "exact", observedAt: NOW, newest: null, source: null,
    points: values.flatMap((value, i) => (value === null ? [] : [{ from: from + i * step, to: from + (i + 1) * step, value, group: null, sampleInterval: 1 }])),
    state: seen === 0 ? "unavailable" : seen === values.length ? "complete" : "partial", reason: seen === 0 ? "rate_limited" : null, ...change,
  };
}
const sum = (values: readonly (number | null)[], metric: Metric = "db_queries"): Series => series(values, { statistic: "total", metric });

test("zero, unknown and unavailable are three answers", () => {
  assert.deepEqual(sumOf(sum([0, 0])), { state: "known", value: 0 });
  assert.deepEqual(sumOf(sum([5, null])), { state: "unknown", reason: "buckets_missing" });
  assert.deepEqual(sumOf(sum([null, null])), { state: "unavailable", reason: "rate_limited" });
  assert.deepEqual(sumOf(null), { state: "unavailable", reason: "not_read" });
});

test("resource use needs a limit, and only complete data says ok", () => {
  assert.deepEqual([resourceUse(series([10, 20]), 100).state, resourceUse(series([10, 80]), 100).state, resourceUse(series([10, 100]), 100).state], ["ok", "near_limit", "at_limit"]);
  assert.equal(resourceUse(series([10, null]), 100).state, "undetermined");
  assert.equal(resourceUse(series([null, 90]), 100).state, "near_limit");
  assert.deepEqual(resourceUse(series([10]), null).usedBps, { state: "unknown", reason: "limit_unknown" });
  assert.deepEqual(resourceUse(series([null]), 100).peak, { state: "unavailable", reason: "rate_limited" });
  assert.throws(() => resourceUse(sum([1]), 100), reason("statistic_has_no_limit"));
  assert.throws(() => resourceUse(series([1]), 0), reason("limit_malformed"));
});

test("a trend needs enough points and earlier use", () => {
  assert.deepEqual(trendBps(series([10, 10, 10, 15, 15, 15])), { state: "known", value: 5_000 });
  assert.deepEqual(trendBps(series([10, 10, 10, 15, 15, null])), { state: "unknown", reason: "too_few_points" });
  assert.deepEqual(trendBps(series([null, null, null, null, null, 9, 9, 9, 9, 9, 9, 9])), { state: "unknown", reason: "too_few_points" });
  assert.deepEqual(trendBps(series([0, 0, 0, 5, 5, 5])), { state: "unknown", reason: "no_earlier_use" });
  assert.equal(trendBps(series([null])).state, "unavailable");
});

test("a backlog has a level, an age and a direction", () => {
  const limits = { messages: 100, ageMs: MINUTE }, now = { ref: "queue-a", observedAt: NOW, backlogMessages: 60, backlogBytes: 1, oldestAgeMs: 10 };
  const falling = backlogOf(now, series([120, 110, 100, 90, 80, 70]), limits);
  assert.deepEqual([falling.state, falling.direction, falling.messagesPerMinute, falling.minutesToEmpty], ["ok", { state: "known", value: "draining" }, { state: "known", value: -2 }, { state: "known", value: 30 }]);
  const rising = backlogOf({ ...now, backlogMessages: 101 }, series([20, 40, 60, 80, 90, 101]), limits);
  assert.deepEqual([rising.state, rising.direction, rising.minutesToEmpty], ["backlog", { state: "known", value: "growing" }, { state: "unknown", reason: "not_draining" }]);
  assert.equal(backlogOf({ ...now, oldestAgeMs: MINUTE + 1 }, null, limits).state, "backlog");
  assert.deepEqual(backlogOf(now, null, limits).direction, { state: "unavailable", reason: "not_read" });
  assert.deepEqual(backlogOf(now, series([50, 50, 50, 50, 50, 50]), limits).direction, { state: "known", value: "steady" });
  const empty = backlogOf({ ...now, backlogMessages: 0, oldestAgeMs: null }, null, limits);
  assert.deepEqual([empty.messages, empty.oldestAgeMs, empty.minutesToEmpty, empty.state], [{ state: "known", value: 0 }, { state: "unknown", reason: "queue_empty" }, { state: "known", value: 0 }, "ok"]);
  const blind = backlogOf({ ref: "queue-a", observedAt: NOW, unavailable: "provider_error" }, series([1, 1, 1, 1, 1, 1]), limits);
  assert.deepEqual([blind.state, blind.messages, blind.minutesToEmpty], ["undetermined", { state: "unavailable", reason: "provider_error" }, { state: "unavailable", reason: "provider_error" }]);
});

test("a database is never called healthy, because its errors cannot be read", () => {
  const found = databaseActivity("db-a", sum([10, 10]), sum([400, 400], "rows_read"), sum([0, 0], "rows_written"), 10);
  assert.deepEqual([found.finding, found.rowsPerQuery, found.rowsWritten, found.errors.state], ["scan_growth", { state: "known", value: 40 }, { state: "known", value: 0 }, "unavailable"]);
  assert.equal(databaseActivity("db-a", sum([10]), sum([300], "rows_read"), null, 10).finding, "no_finding");
  assert.equal(databaseActivity("db-a", sum([10]), sum([300], "rows_read"), null, null).finding, "undetermined");
  assert.deepEqual(databaseActivity("db-a", sum([0]), sum([0]), null, 10).rowsPerQuery, { state: "unknown", reason: "no_queries" });
  assert.equal(databaseActivity("db-a", sum([1, null]), sum([1, 1]), null, 10).finding, "undetermined");
  assert.throws(() => databaseActivity("db-b", sum([1]), null, null, null), reason("series_of_other_resource"));
});

test("a service that nobody read lowers the coverage", () => {
  const one = (ref: string, change: Partial<Coverage> = {}): Coverage => ({ ref, state: "sufficient", notes: [], healthClaim: "supported", ...change });
  const note = { indicator: "delayed", signal: "requests", detail: "x", blocks: true } as const;
  const found = fleetCoverage(["a", "b", "c"], [one("a"), one("b", { state: "limited", healthClaim: "not_supported", notes: [note, { ...note, signal: "errors" }] }), one("z")]);
  assert.deepEqual([found.expected, found.sufficient, found.limited, found.none, found.notObserved, found.notExpected, found.healthClaimsBps, found.notes], [3, 1, 1, 0, ["c"], ["z"], { state: "known", value: 3_333 }, { delayed: 1 }]);
  assert.deepEqual(fleetCoverage(["a", "b"], [one("a"), one("b")]).healthClaimsBps, { state: "known", value: 10_000 });
  assert.deepEqual(fleetCoverage([], []).healthClaimsBps, { state: "unknown", reason: "nothing_declared" });
  assert.throws(() => fleetCoverage(["a"], [one("a"), one("a")]), reason("coverage_repeated"));
});

test("a shared bill is divided only when every project was measured", () => {
  assert.deepEqual(ruleFromUsage("r", "logs", new Map([["demo-gefi", 1], ["other", null]])), { state: "unavailable", reason: "usage_not_measured", projects: ["other"] });
  assert.equal(ruleFromUsage("r", "logs", new Map([["demo-gefi", 0]])).state, "unavailable");
  assert.equal(ruleFromUsage("r", "logs", new Map()).state, "unavailable");
  assert.throws(() => ruleFromUsage("r", "logs", new Map([["a", -1]])), reason("count_malformed"));
  const made = ruleFromUsage("r", "logs", new Map([["demo-gefi", 1], ["idle", 0], ["other", 3]]));
  assert.ok(made.state === "known");
  const card: RateCard = { version: "v1", rates: [{ service: "logs", unit: "rows", price: money("1", "USD"), per: 1, from: 0, to: null }] } as unknown as RateCard;
  const report = estimate(scope(), [{ id: "u", ref: null, service: "logs", unit: "rows", quantity: 100, from, to: NOW }], card, "USD", { from, to: NOW }, [made.rule]);
  assert.equal(report.total && text(report.total), text(money("25", "USD")));
});

const spec = (faults: readonly Fault[], change: Partial<CaseSpec> = {}): CaseSpec => ({ id: "i", category: "i", seed: 77, traffic: 20_000, sample: 1, faults, ...change });
const impact = async (ref: string, s: CaseSpec): Promise<unknown[]> => deploymentImpact(await look(new World(s)), ref).map((i) => [i.finding, i.elsewhere]);

test("wall-clock saturation degrades latency despite low CPU time", async () => {
  const snapshot = await look(new World(spec([], { wallP99Us: 80_000 })));
  const facts = snapshot.services.get("worker-c")!;
  const latency = facts.verdict.checks.find((check) => check.name === "latency")!;
  assert.deepEqual([latency.result, latency.reason, latency.evidence["highestBucketP99"]], ["degraded", "p99_above_target", 80_000]);
  assert.equal(facts.verdict.state, "degraded");

  const outage = await look(new World(spec([], { wallP99Us: 80_000, missing: ["duration"] })));
  const dark = outage.services.get("worker-c")!.verdict;
  const unchecked = dark.checks.find((check) => check.name === "latency")!;
  assert.deepEqual([unchecked.result, unchecked.reason, dark.state], ["unknown", "signal_unavailable", "unknown"]);
});

test("a rise after a deployment is compared with services it cannot have touched", async () => {
  assert.deepEqual(await impact("worker-c", spec([{ kind: "release", ref: "worker-c", ago: 50, share: 3_000 }])), [["rose_only_here", []]]);
  // worker-a depends on worker-b, so its errors are a consequence.
  assert.deepEqual(await impact("worker-b", spec([{ kind: "release", ref: "worker-b", ago: 50, share: 3_000 }])), [["rose_only_here", []]]);
  assert.deepEqual(await impact("worker-c", spec([{ kind: "release", ref: "worker-c", ago: 50, share: 3_000 }, { kind: "permission", ref: "worker-a", ago: 50, share: 3_000 }])), [["rose_elsewhere_too", ["worker-a"]]]);
  assert.deepEqual(await impact("worker-a", spec([{ kind: "dependency", ref: "bank-a", ago: 50, share: 3_000 }], { deployments: [["worker-a", 50]] })), [["rose_elsewhere_too", ["bank-a"]]]);
  assert.deepEqual(await impact("worker-c", spec([], { deployments: [["worker-c", 50]] })), [["no_rise", []]]);
  assert.deepEqual(await impact("worker-c", spec([{ kind: "permission", ref: "worker-c", ago: 100, share: 3_000 }], { deployments: [["worker-c", 50]] })), [["rose_before", []]]);
  assert.deepEqual(await impact("worker-c", spec([], { deployments: [["worker-c", 6]] })), [["undetermined", []]]);
  assert.deepEqual(await impact("worker-c", spec([{ kind: "release", ref: "worker-c", ago: 50, share: 3_000 }],
    { deployments: [["worker-c", 55]] })), [["undetermined", []], ["undetermined", []]]);
  assert.deepEqual(await impact("bank-a", spec([])), []);
});

test("an impact without the numbers for it stays undetermined", async () => {
  const seen = await look(new World(spec([{ kind: "release", ref: "worker-c", ago: 50, share: 3_000 }]))), facts = seen.services.get("worker-c")!;
  const dark = { state: "unavailable", reason: "x" } as const, requests = facts.requests!;
  const hidden = requests.points.map((p) => (p.from === NOW - 40 * MINUTE ? { ...p, sampleInterval: null } : p));
  const cut = requests.points.filter((p) => p.from < NOW - 50 * MINUTE || p.from >= NOW - 15 * MINUTE);
  for (const change of [{ requests: null }, { errors: null }, { requests: { ...requests, ...dark } }, { errors: { ...facts.errors!, ...dark } }, { requests: { ...requests, points: hidden } }, { requests: { ...requests, points: cut } }]) {
    const found = deploymentImpact({ ...seen, services: new Map([...seen.services, ["worker-c", { ...facts, ...change }]]) }, "worker-c");
    assert.deepEqual(found.map((i) => i.finding), ["undetermined"], JSON.stringify(Object.keys(change)));
  }
});

test("a service that could not be measured is no proof that only this one has trouble", async () => {
  const seen = await look(new World(spec([{ kind: "release", ref: "worker-c", ago: 50, share: 3_000 }]))), dark = { state: "unavailable", reason: "x" } as const;
  const found = (change: (ref: string, facts: ServiceFacts) => Partial<ServiceFacts>): string[] =>
    deploymentImpact({ ...seen, services: new Map([...seen.services].map(([ref, facts]) => [ref, { ...facts, ...(ref === "worker-c" ? {} : change(ref, facts)) }])) }, "worker-c").map((i) => i.finding);
  const other = (name: string, change: (facts: ServiceFacts) => Partial<ServiceFacts>) => found((ref, facts) => (ref === name && facts.requests && facts.errors ? change(facts) : {}));
  assert.deepEqual(found(() => ({ requests: null, errors: null })), ["not_compared"]);
  assert.deepEqual(other("worker-a", (f) => ({ errors: { ...f.errors!, ...dark } })), ["not_compared"]);
  assert.deepEqual(other("worker-a", (f) => ({ errors: { ...f.errors!, points: f.errors!.points.map((p) => ({ ...p, value: null })) } })), ["not_compared"]);
  // Known to have had no requests: it says nothing, but another service was measured.
  const zero = (series: NonNullable<ServiceFacts["requests"]>) => ({ ...series, points: series.points.map((p) => ({ ...p, value: 0 })) });
  const still = (f: ServiceFacts): Partial<ServiceFacts> => ({ requests: zero(f.requests!), errors: zero(f.errors!) });
  assert.deepEqual(other("worker-a", (f) => ({ requests: zero(f.requests!) })), ["not_compared"]);
  assert.deepEqual(other("worker-a", still), ["rose_only_here"]);
  assert.deepEqual(found((_, f) => (f.requests && f.errors ? still(f) : {})), ["not_compared"]);
});

test("bad answers of the provider never make a faulty service healthy", async () => {
  const rows = await reliability();
  assert.equal(rows.length, 21);
  for (const row of rows) assert.deepEqual([row.falseHealth, row.calmCalledSick], [0, 0], `${row.mode} ${row.ratePercent}`);
  // The measure itself can tell: with every answer broken, nothing is claimed.
  for (const row of rows.filter((r) => r.ratePercent === 100 && r.mode !== "rows_lost")) assert.equal(row.calmStillClaimed, 0, row.mode);
  assert.ok(rows.some((r) => r.calmStillClaimed > 0));
});

test("an inconclusive nonzero control is insufficient to isolate a deployment regression", async () => {
  const snapshot = await look(new World(spec([{ kind: "release", ref: "worker-c", ago: 50, share: 3_000 }])));
  const services = new Map(snapshot.services);
  const control = services.get("worker-a")!;
  services.set("worker-a", {
    ...control,
    requests: { ...control.requests!, points: control.requests!.points.map((point) => ({ ...point, value: 1 })) },
    errors: { ...control.errors!, points: control.errors!.points.map((point) => ({ ...point, value: 0 })) },
  });
  assert.deepEqual(deploymentImpact({ ...snapshot, services }, "worker-c").map(({ finding }) => finding), ["not_compared"]);
});
