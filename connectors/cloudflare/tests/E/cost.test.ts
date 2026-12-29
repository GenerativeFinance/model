import assert from "node:assert/strict";
import { test } from "node:test";
import { DAY, HOUR, SignalError } from "../../metrics/basics.ts";
import { HOURLY, anomalies, capacity, costPerAcceptedTask, costPerOperation, forecast, type Sample } from "../../cost/analysis.ts";
import { BudgetGuard, budgetFromOpsLimits, opsUsage, type BudgetPolicy } from "../../cost/budget.ts";
import { accountTotal, estimate, reported, view, type BillingSource, type RateCard, type UsageRow } from "../../cost/charges.ts";
import { compare, money, plus, scale, split, sum, text, toMicro } from "../../cost/money.ts";
import { NOW, scope } from "./world.ts";
import contracts from "./fixtures/model-contracts.json" with { type: "json" };

const window = { from: NOW - DAY, to: NOW };
const code = (reason: string) => (e: unknown): boolean => e instanceof SignalError && e.reason === reason;
const iso = (at: number): string => new Date(at).toISOString().replace(".000Z", "Z");
const usd = (value: string) => money(value, "USD");
// Invented prices.
const card: RateCard = { version: "synthetic-1", source: "invented", rates: [
  { service: "worker", unit: "request", from: 0, to: null, price: usd("0.30"), per: 1_000_000 },
  { service: "queue", unit: "operation", from: 0, to: NOW - 12 * HOUR, price: usd("0.40"), per: 1_000_000 },
  { service: "queue", unit: "operation", from: NOW - 12 * HOUR, to: null, price: usd("0.80"), per: 1_000_000 },
] };
const use = (id: string, quantity: number, change: Partial<UsageRow> = {}): UsageRow => ({ id, service: "worker", unit: "request", quantity, ref: "worker-a", ...window, ...change });

test("money is exact, and currencies do not mix", () => {
  assert.equal(text(sum([usd("0.1"), usd("0.2")], "USD")), "0.3");
  assert.equal(text(scale(usd("0.30"), 1, 1_000_000)), "0.0000003");
  assert.equal(text(scale(usd("1"), 1, 3)), "0.333333333334"); // Rounded up.
  assert.equal(text(scale(usd("-1"), 1, 3)), "-0.333333333334");
  assert.equal(toMicro(usd("0.0000001")), 1);
  assert.throws(() => plus(usd("1"), money("1", "EUR")), code("currency_mismatch"));
  for (const bad of ["1e3", "01", "1.", ".5", "NaN", "1,5", "0.1234567890123", 1, null]) assert.throws(() => money(bad, "USD"), code("amount_malformed"));
  assert.throws(() => money("1", "usd"), code("currency_malformed"));
});

test("a split adds up to the whole for any weights", () => {
  for (const [amount, weights] of [["1", [1, 1, 1]], ["0.000000000001", [5, 0, 7]], ["-2.5", [3, 4]], ["12345678.9", [1, 999_999, 7, 0]]] as const) {
    const parts = split(usd(amount), weights);
    assert.equal(text(sum(parts, "USD")), amount);
    weights.forEach((w, i) => { if (w === 0) assert.equal(parts[i]!.pico, 0n); });
  }
  assert.throws(() => split(usd("1"), [0, 0]), code("weights_malformed"));
});

test("an estimate prices owned usage and says that shared usage exists", () => {
  const report = estimate(scope(), [use("a", 2_000_000), use("a", 2_000_000), use("s", 9_000_000, { ref: null }), use("f", 5, { ref: "foreign-worker" })], card, "USD", window);
  assert.deepEqual([text(report.total!), report.state, report.sharedUnattributed, report.duplicates, report.items.length], ["0.6", "complete", true, 1, 1]);
  const shown = JSON.stringify(view(report));
  assert.ok(!shown.includes("9000000") && !shown.includes("foreign"));
  assert.throws(() => estimate(scope(), [use("a", 1), use("a", 2)], card, "USD", window), code("row_id_reused"));
  assert.throws(() => estimate(scope(), [use("a", 1)], card, "EUR", window), code("currency_mismatch"));
});

test("an unknown or changing rate leaves the total open", () => {
  const across = estimate(scope(), [use("a", 1_000_000), use("q", 10, { service: "queue", unit: "operation" })], card, "USD", window);
  assert.deepEqual([across.total, text(across.known!), across.state, across.items[1]!.unpriced], [null, "0.3", "partial", "rate_changed_inside_period"]);
  const later = estimate(scope(), [use("q", 1_000_000, { service: "queue", unit: "operation", from: NOW - HOUR })], card, "USD", { from: NOW - HOUR, to: NOW });
  assert.equal(text(later.total!), "0.8");
  assert.equal(estimate(scope(), [use("x", 1, { service: "unknown" })], card, "USD", window).items[0]!.unpriced, "no_rate");
  assert.deepEqual([estimate(scope(), [], card, "USD", window).total, estimate(scope(), [], card, "USD", window).state], [null, "unavailable"]);
});

test("hours that nobody reported are unknown, and late rows are never paid twice", () => {
  const half = NOW - 12 * HOUR, first = use("a", 1_000_000, { to: half }), second = use("b", 1_000_000, { from: half });
  const whole = estimate(scope(), [second, first, second], card, "USD", window);
  assert.deepEqual([text(whole.total!), whole.state, whole.duplicates, whole.range], ["0.6", "complete", 1, null]);
  for (const rows of [[first], [second], [first, use("b", 1_000_000, { from: half + HOUR })]]) {
    const open = estimate(scope(), rows, card, "USD", window);
    assert.deepEqual([open.total, open.state, open.reason, open.known !== null], [null, "partial", "usage_incomplete", true]);
    assert.equal(costPerOperation(open, 5).state, "unavailable");
  }
  assert.throws(() => estimate(scope(), [first, second, use("late", 1_100_000, { from: half })], card, "USD", window), code("usage_overlaps"));
  assert.throws(() => estimate(scope(), [use("a", 1, { from: NOW, to: NOW })], card, "USD", window), code("usage_period_malformed"));
  const queue = { service: "queue", unit: "operation", ref: "queue-a" };
  assert.equal(estimate(scope(), [first, second], card, "USD", window, [], [queue]).reason, "usage_incomplete");
  assert.equal(estimate(scope(), [first, second], card, "USD", window, [], [{ ...queue, ref: "foreign-queue" }]).state, "complete", "a foreign resource leaves no trace");
  assert.equal(text(estimate(scope(), [use("a", 0)], card, "USD", window).total!), "0", "a reported zero is a zero");
});

test("foreign usage does not change validation, deduplication or an owned cost estimate", () => {
  const owned = use("same", 2);
  const foreign = use("same", -7, { ref: "other-worker" });
  assert.deepEqual(estimate(scope(), [owned, foreign, foreign], card, "USD", window), estimate(scope(), [owned], card, "USD", window));
});

test("sampled usage gives a range beside the estimate", () => {
  const sampled = use("a", 1_000_000, { sampled: { low: 500_000, high: 2_000_000 } });
  const report = estimate(scope(), [sampled, use("b", 1_000_000, { ref: "worker-b" })], card, "USD", window);
  assert.deepEqual([text(report.total!), text(report.range!.low), text(report.range!.high)], ["0.6", "0.45", "0.9"]);
  assert.deepEqual(report.items.map((i) => i.confidence), ["low", "medium"]);
  assert.deepEqual(view(report)["range"], { low: "0.45", high: "0.9" });
  assert.throws(() => estimate(scope(), [use("a", 5, { sampled: { low: 6, high: 7 } })], card, "USD", window), code("sample_range_malformed"));
  assert.equal(estimate(scope(), [{ ...sampled, to: NOW - HOUR }], card, "USD", window).range, null);
});

test("samples in any order give the same anomalies, and a late one can still decide", () => {
  const quiet = Array.from({ length: 6 }, (_, day): Sample => ({ at: NOW - (6 - day) * DAY, value: 1_000 })), hour = { from: NOW, to: NOW + HOUR };
  const all: Sample[] = [...quiet, { at: NOW, value: 9_000 }];
  assert.deepEqual(anomalies([...all].reverse(), HOURLY, hour), anomalies(all, HOURLY, hour));
  assert.equal(anomalies(all, HOURLY, hour).found.length, 1);
  assert.deepEqual(anomalies([...quiet, { at: NOW, value: null }], HOURLY, hour), { found: [], undecided: 1 });
});

test("shared usage is divided only under a rule of the owner", () => {
  const rule = { id: "rule-1", service: "worker", weights: new Map([["demo-gefi", 1], ["demo-other", 3]]) };
  const report = estimate(scope(), [use("s", 4_000_000, { ref: null })], card, "USD", window, [rule]);
  assert.deepEqual([text(report.total!), report.items[0]!.attribution, report.items[0]!.confidence, report.sharedUnattributed], ["0.3", "allocated", "low", false]);
  const sharedOnly = estimate(scope(), [use("s", 1, { ref: null })], card, "USD", window);
  assert.deepEqual([sharedOnly.total, sharedOnly.reason], [null, "shared_usage_unattributed"]);
  const tiny = [use("s", 1, { ref: null })], even = { ...rule, weights: new Map([["demo-gefi", 1], ["demo-other", 1]]) };
  const pieces = ["demo-gefi", "demo-other"].map((project) => estimate(scope({ project }), tiny, card, "USD", window, [even]).items[0]!.quantity);
  assert.equal(pieces.reduce((a, b) => a + b), 1);
  assert.throws(() => estimate(scope(), tiny, card, "USD", window, [even, rule]), code("allocation_rule_repeated"));
});

const charge = (id: string, amount: string, change: Record<string, unknown> = {}): Record<string, unknown> =>
  ({ id, service: "worker", unit: "request", quantity: 1, amount, currency: "USD", kind: "charge", from: iso(window.from), to: iso(window.to), ref: "worker-a", ...change });
const source = (rows: unknown[], completeTo = NOW): BillingSource => ({ state: "authorized", approval: "synthetic", sourceId: "synthetic", completeTo, rows });
const payer = scope({ grants: new Set(["billing"]) });

test("a bill that may not be read is unavailable and never zero", () => {
  const cases = [
    [scope(), source([charge("a", "1")]), "billing_grant_missing"], [payer, { state: "not_authorized" }, "billing_not_authorized"],
    [payer, { state: "not_entitled" }, "billing_not_entitled"], [payer, { state: "failed" }, "billing_failed"],
  ] as const;
  for (const [who, from, reason] of cases) {
    const report = reported(who, from, "USD", window);
    assert.deepEqual([report.state, report.reason, report.total, report.known], ["unavailable", reason, null, null]);
  }
});

test("credits count, late reports stay open, and unknown fields are refused", () => {
  const rows = [charge("a", "5.25"), charge("c", "1.25", { kind: "credit" }), charge("a", "5.25"), charge("s", "700", { ref: null }), charge("o", "9", { ref: "foreign-worker" })];
  const report = reported(payer, source(rows), "USD", window);
  assert.deepEqual([text(report.total!), report.sharedUnattributed, report.duplicates], ["4", true, 1]);
  assert.ok(!JSON.stringify(view(report)).includes("700"));
  const early = reported(payer, source(rows, NOW - HOUR), "USD", window);
  assert.deepEqual([early.total, text(early.known!), early.reason], [null, "4", "reporting_delay"]);
  assert.throws(() => reported(payer, source([charge("a", "1", { card_number: "4111" })]), "USD", window), code("field_unknown"));
  assert.throws(() => reported(payer, source([charge("a", "1", { currency: "EUR" })]), "USD", window), code("currency_mismatch"));
  assert.throws(() => accountTotal(payer, source(rows), "USD", window), code("grant_missing"));
  assert.equal(text(accountTotal(scope({ grants: new Set(["billing", "account_totals"]) }), source(rows), "USD", window)!), "713");
});

const policy = (change: Partial<BudgetPolicy> = {}): BudgetPolicy => ({ project: "demo-gefi", limit: usd("1"), maxCalls: 5, approval: "approval-1", expiresAt: NOW + DAY, ...change });
const refusal = (guard: BudgetGuard, id: string, cost: string | null, calls = 1, now = NOW): string => { const r = guard.reserve(id, cost === null ? null : usd(cost), calls, now); return r.granted ? "granted" : r.reason; };

test("a budget refuses what is unknown, unapproved, late or too much", () => {
  assert.equal(refusal(new BudgetGuard(policy({ approval: null })), "a", "0"), "no_approval");
  assert.equal(refusal(new BudgetGuard(policy({ expiresAt: NOW })), "a", "0"), "expired");
  assert.equal(refusal(new BudgetGuard(policy()), "a", null), "unknown_cost");
  assert.equal(refusal(new BudgetGuard(policy()), "a", "1.000000000001"), "limit_reached");
  assert.equal(refusal(new BudgetGuard(policy()), "a", "1"), "granted");
  assert.equal(refusal(new BudgetGuard(policy()), "a", "0", 6), "calls_exhausted");
});

test("failed and retried calls are paid for, and a new day starts new", () => {
  const guard = new BudgetGuard(policy());
  assert.equal(refusal(guard, "a", "0.4"), "granted");
  guard.settle("a", null); // The call failed and its cost is not known.
  assert.equal(refusal(guard, "a2", "0.4"), "granted");
  guard.settle("a2", usd("0.1"));
  assert.equal(text(guard.spent(NOW)), "0.5");
  assert.equal(refusal(guard, "b", "0.6"), "limit_reached");
  assert.equal(refusal(guard, "b", "0.6", 1, NOW + 13 * HOUR), "granted");
  assert.throws(() => guard.settle("a", null), code("reservation_not_open"));
  assert.throws(() => refusal(guard, "a", "0"), code("reservation_id_reused"));
});

test("a cost above its reservation shuts everything down for good", () => {
  const guard = new BudgetGuard(policy());
  refusal(guard, "a", "0.1");
  guard.settle("a", usd("0.2"));
  assert.deepEqual([guard.stopped, refusal(guard, "b", "0")], ["cost_above_reservation", "shut_down"]);
});

test("limits of pull request 90 become a budget", () => {
  const hosted = budgetFromOpsLimits(contracts.limits_hosted, "demo-gefi", 5);
  assert.deepEqual([text(hosted.limit), hosted.approval], ["2", "approval-1"]);
  assert.equal(refusal(new BudgetGuard({ ...budgetFromOpsLimits(contracts.limits_local, "demo-gefi", 5) }), "a", "0.1"), "no_approval");
  assert.throws(() => budgetFromOpsLimits({ ...contracts.limits_hosted, hosted_approval: null }, "demo-gefi", 5), code("ops_limits_malformed"));
  assert.deepEqual([opsUsage(usd("0.0000015"), 7)["hosted_microusd"], opsUsage(null, 7)["hosted_microusd"]], [2, null]);
});

test("cost per operation and per accepted task need finished work and a complete cost", () => {
  const report = estimate(scope(), [use("a", 1_000_000)], card, "USD", window);
  const per = costPerOperation(report, 7);
  assert.ok(per.state === "known" && text(per.value) === "0.042857142858");
  assert.deepEqual(costPerOperation(report, 0), { state: "unavailable", reason: "nothing_completed" });
  // Three tries, one accepted task: 1.0111 USD in the scorecard and 0.3 USD of cloud use.
  const task = costPerAcceptedTask(report, contracts.scorecard);
  assert.ok(task.state === "known" && text(task.value) === "1.3111" && task.count === 1);
  assert.deepEqual(costPerAcceptedTask(report, contracts.scorecard_none), { state: "unavailable", reason: "nothing_completed" });
  assert.deepEqual(costPerAcceptedTask(report, contracts.scorecard_unpriced), { state: "unavailable", reason: "cost_incomplete" });
  assert.deepEqual(costPerAcceptedTask(report, null), { state: "unavailable", reason: "scorecard_unavailable" });
  assert.deepEqual(costPerAcceptedTask(reported(scope(), source([]), "USD", window), contracts.scorecard), { state: "unavailable", reason: "cost_incomplete" });
});

const hours = (value: (at: number) => number | null): Sample[] => Array.from({ length: 7 * 24 }, (_, i) => NOW - 7 * DAY + i * HOUR).map((at) => ({ at, value: value(at) }));

test("spikes are compared with the same hour of earlier days", () => {
  const daily = (at: number): number => ((at / HOUR) % 24 < 8 ? 50_000 : 5_000);
  const last = { from: NOW - DAY, to: NOW };
  assert.deepEqual(anomalies(hours(daily), HOURLY, last).found, []);
  const spike = anomalies(hours((at) => daily(at) * (at >= NOW - 3 * HOUR ? 4 : 1)), HOURLY, last).found;
  assert.deepEqual(spike.map((a) => [a.from, a.to, a.buckets]), [[NOW - 3 * HOUR, NOW, 3]]);
  const old = anomalies(hours((at) => daily(at) * (at >= NOW - 3 * HOUR || (at >= NOW - 3 * DAY - 3 * HOUR && at < NOW - 3 * DAY) ? 4 : 1)), HOURLY, last).found;
  assert.equal(old.length, 1); // One old spike does not hide the new one.
  const holes = anomalies(hours((at) => (at === NOW - HOUR ? null : daily(at))), HOURLY, last);
  assert.deepEqual([holes.found.length, holes.undecided], [0, 1]);
  assert.equal(anomalies(hours(daily).slice(-48), HOURLY, last).undecided, 24);
  assert.throws(() => anomalies([{ at: 1, value: 1 }, { at: 1, value: 2 }], HOURLY, last), code("sample_repeated"));
});

test("forecast and capacity use complete days, and say when they cannot", () => {
  const days = (values: (number | null)[]): Sample[] => values.map((value, i) => ({ at: NOW + i * DAY, value }));
  const seen = forecast(days([10, 12, 11, 10, 12, 11, 11, 14, null]), 30);
  assert.ok(seen.state === "known" && seen.expected === 330 && seen.low <= seen.expected && seen.high >= seen.expected && seen.backtestErrorPercent === 8);
  assert.equal(forecast(days([1, 2, null, 3, 4, 5, 6]), 30).state, "unavailable");
  assert.deepEqual(capacity(days([10, 20, 30, 40, 50, 60, 70]), 100), { state: "known", usedBps: 7_000, growthPerDay: 10, daysLeft: 3 });
  assert.deepEqual(capacity(days([9, 9, 9, 9, 9, 9, 9]), 100), { state: "known", usedBps: 900, growthPerDay: 0, daysLeft: null });
  assert.deepEqual(capacity(days([9, 9, 9, 9, 9, 9, 9]), null), { state: "unavailable", reason: "limit_unknown" });
});

test("comparison follows value", () => {
  assert.deepEqual([compare(usd("1"), usd("2")), compare(usd("2"), usd("2.0")), compare(usd("-1"), usd("-2"))], [-1, 0, 1]);
});

test("two rates for the same time give no price", () => {
  const twice = { ...card, rates: [card.rates[0]!, { ...card.rates[0]!, price: usd("9") }] };
  assert.equal(estimate(scope(), [use("a", 1)], twice, "USD", window).total, null);
});
