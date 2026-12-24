import assert from "node:assert/strict";
import { test } from "node:test";
import { DAY, HOUR, MINUTE, SignalError, digest, instant } from "../../metrics/basics.ts";
import { plan, request, type SignalRequest } from "../../metrics/plan.ts";
import { effectiveCount, peak, query, slice, total, unsupported, type CallBudget, type SignalResponse } from "../../metrics/query.ts";
import { deploymentReading, queueReading, releaseStatus } from "../../metrics/readings.ts";
import { TEMPLATES, template, type TemplateId } from "../../metrics/templates.ts";
import { NOW, SETTINGS, World, scope } from "./world.ts";
import contracts from "./fixtures/model-contracts.json" with { type: "json" };

const FIVE = 5 * MINUTE;
const iso = (at: number): string => new Date(at).toISOString().replace(".000Z", "Z");
const from = NOW - HOUR, window = { from, to: from + 30 * MINUTE };
const budget = (change: Partial<CallBudget> = {}): CallBudget => ({ maxCalls: 50, maxBytes: 1e9, deadline: NOW + 60_000, ...change });
export const code = (reason: string) => (error: unknown): boolean => error instanceof SignalError && error.reason === reason;

function clock(at = NOW): { now(): number; sleep(ms: number): Promise<void>; slept: number[] } {
  const slept: number[] = [];
  return { now: () => at, sleep: (ms) => { slept.push(ms); at += ms; return Promise.resolve(); }, slept };
}
const wrap = (rows: unknown[], id: TemplateId = "worker_volume"): SignalResponse => {
  const shape = TEMPLATES[id];
  const body = { data: { viewer: { [shape.node]: [{ [shape.dataset]: rows }] } }, errors: null };
  return { status: 200, retryAfterSeconds: null, bytes: 100, body };
};
const row = (at: number, requests: number, errors: number, sampleInterval: number | null = 1, status = "success"): unknown =>
  ({ sum: { requests, errors }, avg: { sampleInterval }, dimensions: { datetimeFiveMinutes: iso(at), status } });
const port = (answer: (request: SignalRequest, call: number) => SignalResponse) => {
  const sent: SignalRequest[] = [];
  return { sent, send: (r: SignalRequest) => { sent.push(r); return Promise.resolve(answer(r, sent.length)); } };
};
const six = Array.from({ length: 6 }, (_, i) => from + i * FIVE);
const ask = (p: ReturnType<typeof port>, change: Partial<CallBudget> = {}, settings = SETTINGS, c = clock(), w = window) =>
  query(scope(), "worker-a", "worker_volume", w, settings, p, c, budget(change));

test("totals match the reference and a repeated read gives the same result", async () => {
  const p = port(() => wrap(six.map((at, i) => row(at, 100 + i, i))));
  const first = await ask(p), again = await ask(p);
  const [requests, errors] = first.series;
  assert.equal(total(requests!).value, 615);
  assert.equal(total(errors!).value, 15);
  assert.equal(requests!.state, "complete");
  assert.equal(requests!.sampling, "exact");
  assert.equal(digest(first), digest(again));
});

test("the request carries a template and checked variables, and no address or text", async () => {
  const p = port(() => wrap([]));
  await ask(p);
  assert.deepEqual(Object.keys(p.sent[0]!).sort(), ["digest", "template", "variables"]);
  assert.deepEqual(p.sent[0]!.variables, { parent: "acc0000demo", target: "w0a1", from: iso(window.from), to: iso(window.to), limit: 10_000 });
  assert.throws(() => template("constructor"), code("template_unknown"));
  for (const providerId of ["x\") { evil }", "https://a.example", ""]) {
    assert.throws(() => request(TEMPLATES.worker_volume, { ref: "worker-a", kind: "worker", providerId, parentId: "acc" }, window, 1), code("provider_id_malformed"));
  }
  assert.ok(Object.values(TEMPLATES).every((t) => Object.isFrozen(t) && !/mutation/i.test(t.document)));
});

test("denied requests reach no provider", async () => {
  const p = port(() => wrap([]));
  const cases = [
    [scope(), "worker-z", "ref_not_in_scope"], [scope({ project: "other", targets: new Map() }), "worker-a", "ref_not_in_scope"],
    [scope({ revoked: true }), "worker-a", "profile_revoked"], [scope({ grants: new Set() }), "worker-a", "grant_missing"],
  ] as const;
  for (const [who, ref, reason] of cases) await assert.rejects(query(who, ref, "worker_volume", window, SETTINGS, p, clock(), budget()), code(reason));
  assert.equal(p.sent.length, 0);
});

test("a reported zero is zero, and a missing bucket is not", async () => {
  const zero = (await ask(port(() => wrap(six.map((at) => row(at, 0, 0)))))).series[0]!;
  assert.deepEqual([total(zero).value, total(zero).missingBuckets, zero.state], [0, 0, "complete"]);
  const hole = (await ask(port(() => wrap(six.filter((_, i) => i !== 2).map((at) => row(at, 10, 0)))))).series[0]!;
  assert.deepEqual([total(hole).value, total(hole).missingBuckets, hole.state], [50, 1, "partial"]);
  assert.deepEqual(hole.gaps, [{ from: six[2], to: six[3], reason: "not_reported" }]);
  const none = (await ask(port(() => wrap([])))).series[0]!;
  assert.deepEqual([total(none).value, none.state, none.reason], [null, "unavailable", "not_reported"]);
});

test("an estimate is marked and keeps the number of rows that were counted", async () => {
  const series = (await ask(port(() => wrap(six.map((at) => row(at, 1_000, 10, 10)))))).series[0]!;
  assert.deepEqual(total(series), { value: 6_000, missingBuckets: 0, estimate: true, counted: 600 });
  const silent = (await ask(port(() => wrap(six.map((at) => row(at, 1_000, 10, null)))))).series[0]!;
  assert.equal(silent.sampling, "unknown");
  assert.equal(total(silent).counted, null);
});

test("a few rows that stand for much traffic limit what a sample can prove", () => {
  assert.equal(effectiveCount([{ value: 1_000, interval: 10 }, { value: 500, interval: 10 }]), 150);
  assert.equal(effectiveCount([{ value: 0, interval: 5 }]), 0);
  const mixed = effectiveCount([{ value: 1_200, interval: 1 }, { value: 120_000, interval: 10_000 }]);
  assert.ok(mixed > 12 && mixed < 13);
});

test("percentiles are never added", async () => {
  const p = port(() => wrap(six.map((at, i) => ({ quantiles: { cpuTimeP50: 1, cpuTimeP99: 100 + i }, avg: { sampleInterval: 1 }, dimensions: { datetimeFiveMinutes: iso(at) } })), "worker_cpu"));
  const { series } = await query(scope(), "worker-a", "worker_cpu", window, SETTINGS, p, clock(), budget());
  assert.throws(() => total(series[1]!), code("statistic_cannot_be_summed"));
  assert.deepEqual(peak(series[1]!), { value: 105, at: six[5] });
});

test("a 200 answer with errors is a failure, even next to data", async () => {
  const p = port(() => ({ ...wrap(six.map((at) => row(at, 1, 0))), body: { data: { viewer: { accounts: [{ workersInvocationsAdaptive: [] }] } }, errors: [{ message: "secret text" }] } }));
  const { series, usage } = await ask(p);
  assert.deepEqual([series[0]!.state, series[0]!.reason, usage.calls], ["unavailable", "provider_error", 1]);
  assert.ok(!JSON.stringify(series).includes("secret text"));
});

test("a busy provider gets two retries that respect its wait, within the deadline", async () => {
  const c = clock();
  const busy: SignalResponse = { status: 429, retryAfterSeconds: 2, bytes: 10, body: null };
  const heals = await ask(port((_, n) => (n < 3 ? busy : wrap(six.map((at) => row(at, 1, 0))))), {}, SETTINGS, c);
  assert.deepEqual([heals.usage.calls, heals.usage.retries, c.slept], [3, 2, [2_000, 2_000]]);
  const stays = await ask(port(() => busy));
  assert.deepEqual([stays.usage.calls, stays.series[0]!.reason], [3, "rate_limited"]);
  const long = await ask(port(() => ({ ...busy, retryAfterSeconds: 3_600 })));
  assert.equal(long.usage.calls, 1);
  const soon = await ask(port(() => busy), { deadline: NOW + 500 });
  assert.equal(soon.usage.calls, 1);
});

test("a permission error is not retried", async () => {
  const { usage, series } = await ask(port(() => ({ status: 403, retryAfterSeconds: null, bytes: 1, body: null })));
  assert.deepEqual([usage.calls, series[0]!.state], [1, "unavailable"]);
});

test("the call and byte limits hold, and what was read stays", async () => {
  const short = { ...SETTINGS, maxDurationSeconds: 600 };
  const answer = (r: SignalRequest): SignalResponse => wrap(six.filter((at) => at >= Date.parse(r.variables.from) && at < Date.parse(r.variables.to)).map((at) => row(at, 10, 0)));
  const calls = port(answer);
  const { series } = await ask(calls, { maxCalls: 1 }, short);
  assert.equal(calls.sent.length, 1);
  assert.deepEqual([series[0]!.state, total(series[0]!).value, series[0]!.gaps[0]!.reason], ["partial", 20, "budget_exhausted"]);
  const bytes = port(answer);
  await ask(bytes, { maxBytes: 150 }, short);
  assert.equal(bytes.sent.length, 2);
});

test("parts touch without overlap, and a repeated row counts once", async () => {
  const short = { ...SETTINGS, maxDurationSeconds: 600 };
  const p = port((r) => wrap(six.filter((at) => at >= Date.parse(r.variables.from) && at < Date.parse(r.variables.to)).flatMap((at) => [row(at, 10, 0), row(at, 10, 0)])));
  const { series } = await ask(p, {}, short);
  assert.equal(p.sent.length, 3);
  assert.equal(total(series[0]!).value, 60);
});

test("rows that disagree about one bucket are not used", async () => {
  const { series } = await ask(port(() => wrap([...six.map((at) => row(at, 10, 0)), row(six[1]!, 99, 0)])));
  assert.equal(total(series[0]!).value, 50);
  assert.equal(series[0]!.gaps[0]!.reason, "conflicting_rows");
});

test("a page that may be cut is split until it fits", async () => {
  const small = { ...SETTINGS, maxPageSize: 3 };
  const p = port((r) => wrap(six.filter((at) => at >= Date.parse(r.variables.from) && at < Date.parse(r.variables.to)).slice(0, 3).map((at) => row(at, 10, 0))));
  const { series } = await ask(p, {}, small);
  assert.equal(total(series[0]!).value, 60);
  assert.equal(series[0]!.state, "complete");
  const { series: tight } = await ask(p, {}, { ...SETTINGS, maxPageSize: 1 });
  assert.deepEqual([tight[0]!.state, tight[0]!.reason], ["unavailable", "row_limit"]);
});

test("malformed answers give a gap and no numbers", async () => {
  const bad = [
    row(six[0]! + 1_000, 1, 0), row(NOW + DAY, 1, 0), row(six[0]!, -1, 0), row(six[0]!, Number.NaN, 0), row(six[0]!, "5" as never, 0),
    { sum: { requests: 1, errors: 0 }, dimensions: { datetimeFiveMinutes: "2026-02-30T00:00:00Z", status: "success" } }, row(six[0]!, 1, 0, 0.5), null,
  ];
  for (const item of bad) {
    const { series } = await ask(port(() => wrap([item])));
    assert.deepEqual([series[0]!.state, series[0]!.reason], ["unavailable", "malformed_response"]);
  }
  const throws = { send: () => Promise.reject(new Error("Bearer abc")) };
  const { series } = await query(scope(), "worker-a", "worker_volume", window, SETTINGS, throws, clock(), budget());
  assert.ok(series[0]!.state === "unavailable" && !JSON.stringify(series).includes("Bearer"));
});

test("only confirmed datasets and fields are queried", async () => {
  const p = port(() => wrap([]));
  const variants = [
    [undefined, "dataset_settings_unknown"], [{ ...SETTINGS, enabled: false }, "dataset_not_enabled"],
    [{ ...SETTINGS, availableFields: ["sum_requests"] }, "field_not_available"], [{ ...SETTINGS, maxNumberOfFields: 1 }, "too_many_fields"],
  ] as const;
  for (const [settings, reason] of variants) {
    const { series } = await query(scope(), "worker-a", "worker_volume", window, settings, p, clock(), budget());
    assert.deepEqual([series[0]!.state, series[0]!.reason], ["unavailable", reason]);
  }
  assert.equal(p.sent.length, 0);
  assert.deepEqual([unsupported(scope(), "worker-a", "db_errors", window, NOW).reason, unsupported(scope(), "worker-a", "db_errors", window, NOW).state], ["only_in_sql_api_not_registered", "unavailable"]);
});

test("time outside retention, and time to come, are gaps and not queries", () => {
  const shape = TEMPLATES.worker_volume;
  const made = plan(shape, { from: NOW - 2 * HOUR, to: NOW + HOUR }, { ...SETTINGS, notOlderThanSeconds: 3_600 }, NOW);
  assert.deepEqual(made.parts, [{ from: NOW - HOUR, to: NOW }]);
  assert.deepEqual(made.gaps.map((g) => g.reason), ["expired_retention", "not_yet_ingested"]);
  for (const w of [{ from: NOW - 10 * DAY, to: NOW - 9 * DAY }, { from: NOW + HOUR, to: NOW + 2 * HOUR }]) {
    const none = plan(shape, w, { ...SETTINGS, notOlderThanSeconds: 3_600 }, NOW);
    assert.equal(none.parts.length, 0);
    assert.equal(none.gaps.reduce((a, g) => a + g.to - g.from, 0), w.to - w.from);
  }
  for (const [w, reason] of [[{ from: NOW + 1, to: NOW + FIVE }, "window_not_aligned"], [{ from: NOW, to: NOW }, "window_malformed"], [{ from: 0, to: 2 * DAY }, "window_too_long"], [{ from: Number.NaN, to: NOW }, "window_malformed"]] as const) {
    assert.throws(() => plan(shape, w, SETTINGS, NOW), code(reason));
  }
});

test("a slice of a day equals a read of the shorter window", async () => {
  const world = new World({ id: "x", category: "x", seed: 3, traffic: 900, sample: 1, faults: [] });
  const day = await query(scope(), "worker-a", "worker_volume", { from: NOW - DAY, to: NOW }, SETTINGS, world.signals, clock(), budget());
  const part = await query(scope(), "worker-a", "worker_volume", window, SETTINGS, world.signals, clock(), budget());
  assert.deepEqual(slice(day.series[0]!, window), part.series[0]);
  assert.throws(() => slice(part.series[0]!, { from: NOW - DAY, to: NOW }), code("slice_outside_window"));
});

test("queue age and depth come from one reading, and a stuck clock is not negative age", async () => {
  const read = (result: unknown, status = 200) => ({ read: () => Promise.resolve({ status, retryAfterSeconds: null, bytes: 1, body: { success: status === 200, result } }) });
  const ok = await queueReading(scope(), "queue-a", read({ backlog_count: 5, backlog_bytes: 9, oldest_message_timestamp_ms: NOW - 4_000 }), NOW);
  assert.deepEqual(ok, { ref: "queue-a", observedAt: NOW, backlogMessages: 5, backlogBytes: 9, oldestAgeMs: 4_000 });
  const reasons = [];
  for (const [r, s] of [[{ backlog_count: 5, backlog_bytes: 9 }, 200], [{ backlog_count: 1, backlog_bytes: 1, oldest_message_timestamp_ms: NOW + HOUR }, 200], [null, 403], [{}, 200]] as const) {
    const answer = await queueReading(scope(), "queue-a", read(r, s), NOW);
    reasons.push("unavailable" in answer ? answer.unavailable : "read");
  }
  assert.deepEqual(reasons, ["queue_age_not_reported", "malformed_response", "provider_denied", "malformed_response"]);
});

test("deployments are ordered, and shares that do not add up are refused", async () => {
  const read = (deployments: unknown) => ({ read: () => Promise.resolve({ status: 200, retryAfterSeconds: null, bytes: 1, body: { success: true, result: { deployments } } }) });
  const item = (at: string, ...shares: [string, number][]) => ({ created_on: at, versions: shares.map(([version_id, percentage]) => ({ version_id, percentage })) });
  const found = await deploymentReading(scope(), "worker-a", read([item("2026-01-01T00:00:00Z", ["v1", 100]), item("2026-01-02T00:00:00Z", ["v1", 90], ["v2", 10])]), NOW);
  assert.ok("deployments" in found && found.deployments[0]!.versions[1]!.shareBps === 1_000);
  const bad = await deploymentReading(scope(), "worker-a", read([item("2026-01-01T00:00:00Z", ["v1", 60])]), NOW);
  assert.ok("unavailable" in bad);
});

test("a release review of pull request 89 is read strictly", () => {
  const status = releaseStatus(contracts.release_review);
  assert.equal(status.integration, "mock");
  assert.match(status.evidenceDigest, /^[0-9a-f]{64}$/);
  assert.throws(() => releaseStatus({ ...contracts.release_review, qualifies: true }), code("release_review_malformed"));
  assert.throws(() => releaseStatus({ ...contracts.release_review, extra: 1 }), code("field_unknown"));
});

test("impossible dates are refused", () => {
  for (const text of ["2026-02-30T00:00:00Z", "2026-01-01T00:00:00+01:00", "2026-01-01", "", 5]) assert.throws(() => instant(text), code("timestamp_malformed"));
});
