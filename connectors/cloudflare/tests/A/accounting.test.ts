/** Lists, limits and answers that a provider or a proxy gets wrong, and many callers at once. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { createConnector, RateAccountant } from "../../index.ts";
import type { Answer, FailureResult, Result } from "../../index.ts";
import type { Json } from "../../contracts/v1/canonical.ts";
import { readRateHeaders } from "../../transport/ratelimit.ts";
import { ACCOUNT_ID, common, demoContext, demoPorts, ManualClock, MockTransport, ok, respond, RESOURCES, WORKER_SETTINGS } from "../../testing.ts";

const summary = { tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "summary" } };
const reason = (result: Result) => (result.status === "error" ? result.error.reason : result.status);
const uuid = (i: number) => `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`;
const context = demoContext({
  resources: [
    ...RESOURCES,
    ...Array.from({ length: 60 }, (_, i) => ({
      ref: `db-x${i}`, kind: "d1_database" as const, nativeId: uuid(i), label: `db ${i}`, revision: null, profile: "demo-dev", env: "dev" as const,
      parentRef: "acct-a", accountId: ACCOUNT_ID, zoneId: null,
    })),
  ],
});
const databases = (limit: number) => ({ tool: "cf_list", input: { ...common(), kind: "d1_database", page: { limit } } });
const buckets = { tool: "cf_list", input: { ...common(), kind: "r2_bucket", page: { limit: 10 } } };

function setup(reply: ConstructorParameters<typeof MockTransport>[0], config: object = {}) {
  const transport = new MockTransport(reply);
  const clock = new ManualClock(8_000);
  const ports = demoPorts(transport);
  const connector = createConnector({ clock, ...config });
  return { transport, clock, run: (request: unknown) => connector.invoke(context, request, ports) };
}
/** Sixty databases in pages, with whatever the provider says about their number. */
const listed = (info: Readonly<Record<string, Json>>) => (request: { url: string }) => {
  const query = new URL(request.url).searchParams;
  const [page, size] = [Number(query.get("page") ?? 1), Number(query.get("per_page"))];
  return ok(Array.from({ length: 60 }, (_, i) => ({ uuid: uuid(i) })).slice((page - 1) * size, page * size), info);
};

test("a total that the list itself disproves never ends it as complete", async (t) => {
  for (const total of [0, 1, 24, 59]) {
    await t.test(`says ${total} of 60`, async () => {
      const { run } = setup(listed({ total_count: total }));
      const result = (await run(databases(100))) as Answer<"cf_list">;
      assert.equal(result.data!.resources.length, 60, "all of them are read");
      assert.deepEqual([result.status, result.coverage.complete, result.coverage.gaps], ["partial", false, ["source_changed"]]);
    });
  }
  for (const total of ["60", -1, 2.5, null, 1e21, {}]) {
    await t.test(`a total that is no count: ${JSON.stringify(total)}`, async () => {
      const result = (await setup(listed({ total_count: total })).run(databases(100))) as Answer<"cf_list">;
      assert.deepEqual([result.status, result.data!.resources.length, result.coverage.complete], ["ok", 60, true]);
    });
  }
});

test("a total that is too high is noticed as well", async () => {
  const result = (await setup(listed({ total_count: 61 })).run(databases(100))) as Answer<"cf_list">;
  assert.deepEqual([result.status, result.coverage.gaps], ["partial", ["source_changed"]]);
});

test("a cursor of the provider has a sensible size", async (t) => {
  // A list of buckets is always partial: it covers the default jurisdiction only.
  for (const [name, cursor, requests, expected] of [
    ["long but plausible", "c".repeat(2048), 2, "partial"], ["too long", "c".repeat(100_000), 1, "provider_schema_changed"],
  ] as const) {
    await t.test(name, async () => {
      const { run, transport } = setup((_, index) => ok({ buckets: [] }, index === 0 ? { cursor } : {}));
      const result = await run(buckets);
      assert.equal(reason(result), expected, JSON.stringify(result));
      assert.equal(transport.requests.length, requests);
    });
  }
});

test("a partial answer inside a success is not data", async () => {
  const body = JSON.stringify({ success: true, result: WORKER_SETTINGS });
  const { run, transport } = setup(() => respond(206, body, { "content-range": "bytes 0-9/20" }));
  assert.equal(reason(await run(summary)), "response_interrupted");
  assert.equal(transport.requests.length, 3, "it is tried again like every interrupted read");
});

test("a wait that no limit of the provider can explain does not lock the credential for years", async () => {
  const { run, transport } = setup(() => respond(429, "", { "retry-after": "999999999" }));
  const first = (await run(summary)) as FailureResult;
  assert.deepEqual([first.error.reason, first.error.retryAfterMs], ["rate_limited", 3_600_000]);
  assert.equal(transport.requests.length, 1);
  const clock = new ManualClock();
  const rates = new RateAccountant();
  rates.observe("vault", "rest", 429, readRateHeaders({ "retry-after": "999999999" }, clock.now()), clock);
  assert.equal(rates.admit("vault", "rest", clock), 3_600_000);
  clock.advance(3_600_000);
  assert.equal(rates.admit("vault", "rest", clock), 0);
  assert.deepEqual(readRateHeaders({ ratelimit: '"default";r=0;t=999999999' }, 0).resetMs, 3_600_000);
});

test("refusals without a time make the other calls wait too, longer each time", () => {
  const clock = new ManualClock(1_000);
  const rates = new RateAccountant();
  const none = { remaining: null, resetMs: null, retryAfterMs: null };
  const waits = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map(() => {
    clock.advance(rates.admit("vault", "rest", clock));
    assert.equal(rates.admit("vault", "rest", clock), 0);
    rates.observe("vault", "rest", 429, none, clock);
    return rates.admit("vault", "rest", clock);
  });
  assert.deepEqual(waits, [0, 500, 1_000, 2_000, 4_000, 8_000, 16_000, 32_000, 60_000, 60_000]);
  assert.equal(rates.admit("other", "rest", clock), 0);
  clock.advance(60_000);
  assert.equal(rates.admit("vault", "rest", clock), 0);
  rates.observe("vault", "rest", 200, none, clock);
  rates.observe("vault", "rest", 429, none, clock);
  assert.equal(rates.admit("vault", "rest", clock), 0, "an answer that worked starts it again");
});

test("the number that the provider has left is shared by all calls at once", async () => {
  const rates = new RateAccountant();
  const clock = new ManualClock(1_000);
  const left = (remaining: number, seconds: number) => ({ remaining, resetMs: seconds * 1000, retryAfterMs: null });
  assert.equal(rates.admit("vault", "rest", clock), 0);
  rates.observe("vault", "rest", 200, left(5, 30), clock);
  const waits = Array.from({ length: 20 }, () => rates.admit("vault", "rest", clock));
  assert.equal(waits.filter((wait) => wait === 0).length, 5);
  assert.ok(waits.slice(5).every((wait) => wait === 30_000));
  // Answers arrive in any order. A late one with a higher number gives nothing back.
  rates.observe("vault", "rest", 200, left(4, 30), clock);
  assert.equal(rates.admit("vault", "rest", clock), 30_000);
  assert.equal(rates.admit("vault", "graphql", clock), 0);
  clock.advance(30_000);
  assert.equal(rates.admit("vault", "rest", clock), 0, "after the reset only the published limit holds");
});

test("each named provider window is counted after a shorter one expires", () => {
  const rates = new RateAccountant();
  const clock = new ManualClock();
  const rate = readRateHeaders({ ratelimit: '"burst";r=1;t=10, "long";r=2;t=300' }, clock.now());
  rates.observe("vault", "rest", 200, rate, clock);
  assert.equal(rates.admit("vault", "rest", clock), 0);
  assert.equal(rates.admit("vault", "rest", clock), 10_000);
  clock.advance(10_000);
  assert.equal(rates.admit("vault", "rest", clock), 0);
  assert.equal(rates.admit("vault", "rest", clock), 290_000);
  clock.advance(290_000);
  assert.equal(rates.admit("vault", "rest", clock), 0);
});

test("a hundred calls at once stay inside what the provider allows", async () => {
  let served = 0;
  const { run, transport } = setup(() => {
    served += 1;
    return respond(200, JSON.stringify({ success: true, result: WORKER_SETTINGS }), { ratelimit: `"default";r=${Math.max(0, 10 - served)};t=600` });
  });
  assert.equal(reason(await run(summary)), "ok");
  const results = await Promise.all(Array.from({ length: 100 }, () => run(summary)));
  const states = results.map(reason);
  assert.equal(states.filter((state) => state === "ok").length, 9);
  assert.equal(states.filter((state) => state === "rate_limited").length, 91);
  assert.equal(transport.requests.length, 10);
});
