import assert from "node:assert/strict";
import { test } from "node:test";
import { createConnector, createHostContext, OPERATIONS, RateAccountant } from "../../index.ts";
import type { Answer, FailureResult, HandlerScope, Ports, ProviderResponse, Result } from "../../index.ts";
import { MAX_BODY_CHUNKS } from "../../transport/body.ts";
import {
  ACCOUNT_ID, common, contextInput, demoContext, demoPorts, DemoPolicy, ManualClock, MemoryBudget, MemoryJournal, MockTransport, ok,
  respond, RESOURCES, WORKER_SETTINGS,
} from "../../testing.ts";

const summary = (over: object = {}) => ({ tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "summary", ...over } });
const workers = (over: object = {}) => ({ tool: "cf_list", input: { ...common(), kind: "worker", page: { limit: 2 }, ...over } });
const databases = (page: object) => ({ tool: "cf_list", input: { ...common(), kind: "d1_database", page } });
const reason = (result: Result) => (result.status === "error" ? result.error.reason : result.status);

function setup(reply: ConstructorParameters<typeof MockTransport>[0], over: Partial<Ports> = {}, config: object = {}) {
  const transport = new MockTransport(reply);
  const clock = new ManualClock(8_000);
  const ports = demoPorts(transport, over);
  const connector = createConnector({ clock, ...config });
  const run = (request: unknown, context = demoContext(), signal?: AbortSignal) => connector.invoke(context, request, ports, signal);
  return { transport, clock, ports, run };
}
const good = () => ok(WORKER_SETTINGS);

test("statuses map to stable reasons, and only passing faults are retried", async (t) => {
  for (const [status, expected, requests] of [
    [400, "provider_rejected", 1], [401, "provider_unauthenticated", 1], [403, "provider_forbidden", 1], [404, "provider_not_found", 1],
    [409, "provider_conflict", 1], [429, "rate_limited", 3], [500, "provider_unavailable", 3], [503, "provider_unavailable", 3],
    [302, "provider_schema_changed", 1],
  ] as const) {
    await t.test(String(status), async () => {
      const { run, transport } = setup(() => respond(status, "provider text", { location: "https://example.com/" }));
      const result = (await run(summary())) as FailureResult;
      assert.equal(result.error.reason, expected);
      assert.equal(transport.requests.length, requests);
      assert.equal(result.costUnits, requests);
      assert.ok(!JSON.stringify(result).includes("provider text"));
    });
  }
});

test("429 waits as long as Retry-After says", async () => {
  const { run, clock } = setup([respond(429, "", { "retry-after": "3" }), good()]);
  assert.equal((await run(summary())).status, "ok");
  assert.ok(clock.waits.includes(3000));
});

test("429 that outlasts the deadline is returned at once", async () => {
  const { run, transport } = setup([respond(429, "", { "Retry-After": "60" }), good()]);
  const result = (await run(summary())) as FailureResult;
  assert.deepEqual([result.error.reason, result.error.retryAfterMs, result.error.retryable], ["rate_limited", 60_000, true]);
  assert.equal(transport.requests.length, 1);
});

test("a service Retry-After also holds other calls on the same credential", async () => {
  const { run, transport } = setup([respond(503, "", { "retry-after": "60" }), good()]);
  const first = (await run(summary())) as FailureResult;
  assert.deepEqual([first.error.reason, first.error.retryAfterMs], ["provider_unavailable", 60_000]);
  assert.equal(reason(await run(summary())), "rate_limited");
  assert.equal(transport.requests.length, 1);
});

test("a rate limit is remembered across calls and is separate per credential", async () => {
  const { run, transport } = setup((_, index) => (index === 0 ? respond(200, JSON.stringify({ success: true, result: WORKER_SETTINGS }), { ratelimit: '"default";r=0;t=30' }) : good()));
  assert.equal((await run(summary())).status, "ok");
  assert.equal(reason(await run(summary())), "rate_limited");
  assert.equal(transport.requests.length, 1);
  assert.equal((await run(summary(), createHostContext(contextInput({ vaultBinding: "vault-other" })))).status, "ok");
});

test("the published limit holds before Cloudflare has to enforce it", async () => {
  const { run, transport } = setup(good, {}, { rates: new RateAccountant({ rest: 2 }) });
  const results = [];
  for (let i = 0; i < 3; i += 1) results.push(reason(await run(summary())));
  assert.deepEqual(results, ["ok", "ok", "rate_limited"]);
  assert.equal(transport.requests.length, 2);
});

test("HTTP 200 with a provider failure is a failure", async () => {
  const failure = (code: number) => respond(200, JSON.stringify({ success: false, errors: [{ code, message: "secret text" }], result: null }));
  for (const [code, expected] of [[7003, "provider_rejected"], [10000, "provider_unauthenticated"]] as const) {
    const { run } = setup(() => failure(code));
    const result = await run(summary());
    assert.equal(reason(result), expected);
    assert.ok(!JSON.stringify(result).includes("secret text"));
  }
});

test("interrupted and malformed answers never count as data", async (t) => {
  const text = JSON.stringify({ success: true, result: WORKER_SETTINGS });
  const broken = (body: AsyncIterable<Uint8Array>): ProviderResponse => ({ status: 200, headers: { "content-type": "application/json" }, body });
  const cases: readonly [string, () => ProviderResponse | Error, string][] = [
    ["cut JSON", () => respond(200, text.slice(0, -5)), "response_interrupted"],
    ["short body", () => respond(200, text, { "content-length": String(text.length + 1) }), "response_interrupted"],
    ["reset", () => broken((async function* () { yield Buffer.from(text.slice(0, 9)); throw new Error("ECONNRESET"); })()), "response_interrupted"],
    ["no connection", () => new Error("ECONNREFUSED"), "provider_unavailable"],
    ["HTML", () => respond(200, "<html>", { "content-type": "text/html" }), "provider_schema_changed"],
    ["no envelope", () => respond(200, "[]"), "provider_schema_changed"],
    ["prototype key", () => respond(200, '{"success":true,"result":{"__proto__":{"a":1}}}'), "provider_schema_changed"],
    ["nonfinite value", () => respond(200, '{"success":true,"result":{"number":1e999}}'), "provider_schema_changed"],
    ["not UTF-8", () => respond(200, Buffer.from([0x22, 0xff, 0x22])), "provider_schema_changed"],
  ];
  for (const [name, reply, expected] of cases) {
    await t.test(name, async () => assert.equal(reason(await setup(reply).run(summary())), expected));
  }
});

test("an oversized answer is dropped while it is read", async () => {
  let chunks = 0;
  const endless = (async function* () { for (;;) { chunks += 1; yield Buffer.alloc(1024 * 1024); } })();
  const { run } = setup([{ status: 200, headers: { "content-type": "application/json" }, body: endless }]);
  assert.equal(reason(await run(summary())), "response_too_large");
  assert.equal(chunks, 9);
  const declared = setup([respond(200, "{}", { "content-length": "999999999" })]);
  assert.equal(reason(await declared.run(summary())), "response_too_large");
});

test("an error while dropping an oversized body preserves the original response error", async () => {
  let dropped = false;
  const body: AsyncIterable<Uint8Array> = { [Symbol.asyncIterator]: () => ({
    next: async () => ({ done: false, value: Buffer.alloc(1) }),
    return: () => { dropped = true; throw new Error("fixture cleanup failed"); },
  }) };
  const { run } = setup([{ status: 200, headers: { "content-length": "999999999" }, body }]);
  assert.equal(reason(await run(summary())), "response_too_large");
  assert.equal(dropped, true);
});

test("the byte limit also bounds work on a stream of empty chunks", async () => {
  let fragments = 0;
  const body = (async function* () {
    for (let i = 0; i <= MAX_BODY_CHUNKS; i += 1) {
      fragments += 1;
      yield Buffer.alloc(0);
    }
  })();
  const { run, transport } = setup([{ status: 200, headers: {}, body }]);
  assert.equal(reason(await run(summary())), "response_too_large");
  assert.equal(transport.requests.length, 1);
  assert.equal(fragments, MAX_BODY_CHUNKS + 1);
});

test("a provider that hangs ends at the caller's deadline", async () => {
  const { run, ports, clock } = setup(() => "hang");
  const result = (await run(summary({ deadlineMs: 5_000 }))) as FailureResult;
  assert.equal(result.error.reason, "deadline_exceeded");
  assert.equal(clock.now() - Date.parse("2026-01-01T00:00:00Z"), 5_000);
  assert.equal((ports.journal as MemoryJournal).records.at(-1)?.outcome, "timeout");
});

test("a body that hangs ends at the deadline as well", async () => {
  const body = (async function* () { yield Buffer.from("{"); await new Promise(() => {}); })();
  const { run } = setup([{ status: 200, headers: { "content-type": "application/json" }, body }]);
  assert.equal(reason(await run(summary({ deadlineMs: 1_000 }))), "deadline_exceeded");
});

test("the caller can cancel", async () => {
  const controller = new AbortController();
  const { run } = setup(() => { setImmediate(() => controller.abort()); return "hang"; });
  assert.equal(reason(await run(summary({ deadlineMs: 30_000 }), demoContext(), controller.signal)), "cancelled");
});

test("a cancelled call does not come back from its wait before a retry", async () => {
  const controller = new AbortController();
  // Longer than the clock passes by itself, so the call is still waiting when it is cancelled.
  const { run, transport } = setup(() => { setImmediate(() => controller.abort()); return respond(429, "", { "retry-after": "20" }); });
  assert.equal(reason(await run(summary({ deadlineMs: 30_000 }), demoContext(), controller.signal)), "cancelled");
  await new Promise(setImmediate);
  assert.equal(transport.requests.length, 1);
});

test("a setting that became a structure is reported and not dropped in silence", async () => {
  const result = (await setup(() => ok({ ...(WORKER_SETTINGS as object), usage_model: { name: "standard" } })).run(summary())) as Answer;
  assert.deepEqual([result.status, result.coverage.gaps], ["partial", ["provider_field_changed"]]);
});

test("authorization withdrawn between two requests stops the second one", async () => {
  const policy = new DemoPolicy();
  const { run, transport } = setup(() => { policy.revoked = true; return respond(500, ""); }, { policy });
  assert.equal(reason(await run(summary())), "scope_revoked");
  assert.equal(transport.requests.length, 1);
});

test("authorization withdrawn during the last request withholds the data", async () => {
  const policy = new DemoPolicy();
  const { run } = setup(() => { policy.revoked = true; return good(); }, { policy });
  assert.equal(reason(await run(summary())), "scope_revoked");
});

test("operations that are off, quarantined or outside the call are refused without a request", async (t) => {
  const reach = (operation: string) => ({
    handlers: { cf_inspect: async (_: unknown, { gateway, targets }: HandlerScope) => { await gateway.read(operation, { target: targets[0]! }); return assert.fail(); } },
  });
  const containers = { tool: "cf_list", input: { ...common(), kind: "container", page: { limit: 1 } } };
  const everything = new DemoPolicy({ operations: [...OPERATIONS.keys()] });
  const cases: readonly [string, unknown, Partial<Ports>, object, string][] = [
    ["no confirmed permission", containers, { policy: everything }, {}, "operation_disabled"],
    ["enabling cannot help it", containers, { policy: everything }, { enabledOperations: ["containers.applications.list"] }, "operation_disabled"],
    ["left out by policy", containers, {}, {}, "policy_denied"],
    ["quarantined", summary(), {}, { quarantined: new Set(["workers.settings.get"]) }, "operation_quarantined"],
    ["from another tool", summary(), reach("workers.scripts.delete"), {}, "unsupported_operation"],
    ["unknown", summary(), reach("workers.scripts.publish"), {}, "unsupported_operation"],
    ["gated by default", summary({ ref: "db-a", view: "schema" }), reach("d1.query.read"), {}, "operation_disabled"],
  ];
  for (const [name, request, over, config, expected] of cases) {
    await t.test(name, async () => {
      const { run, transport } = setup(good, over, config);
      assert.equal(reason(await run(request)), expected);
      assert.equal(transport.requests.length, 0);
    });
  }
  assert.throws(() => createConnector({ enabledOperations: ["shell.exec"] }), TypeError);
});

test("a read sends the body that it was given, also when a retry comes later", async () => {
  let replies = 0;
  const handlers: Partial<Ports> = { handlers: { cf_inspect: async (_: unknown, { gateway, targets }: HandlerScope) => {
    const body = { sql: "SELECT 1" };
    const running = gateway.read("d1.query.read", { target: targets[0]!, body });
    body.sql = "SELECT 2";
    await running;
    throw new Error("the answer does not matter here");
  } } };
  const { run, transport } = setup(() => (replies++ === 0 ? respond(500, "") : ok([])), handlers, { enabledOperations: ["d1.query.read"] });
  await run(summary({ ref: "db-a", view: "schema" }), demoContext({ capabilities: ["R", "S"] }));
  assert.deepEqual(transport.requests.map((request) => JSON.parse(Buffer.from(request.body!).toString())), [{ sql: "SELECT 1" }, { sql: "SELECT 1" }]);
});

// Paging -------------------------------------------------------------------------------------------------------------

const many = 25;
const names = Array.from({ length: many }, (_, i) => `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`);
const manyContext = (over = {}) => demoContext({
  resources: [
    ...RESOURCES,
    ...names.map((nativeId, i) => ({
      ref: `db-x${i}`, kind: "d1_database" as const, nativeId, label: `db ${i}`, revision: null, profile: "demo-dev", env: "dev" as const,
      parentRef: "acct-a", accountId: ACCOUNT_ID, zoneId: null,
    })),
  ],
  ...over,
});
/** A page-numbered list of `items`, as the provider serves it. */
const pages = (items: readonly string[], total = true) => (request: { url: string }) => {
  const query = new URL(request.url).searchParams;
  const [page, size] = [Number(query.get("page") ?? 1), Number(query.get("per_page"))];
  return ok(items.slice((page - 1) * size, page * size).map((uuid) => ({ uuid })), total ? { total_count: items.length } : {});
};
async function collect(run: ReturnType<typeof setup>["run"], limit: number, context = manyContext()) {
  const refs: string[] = [];
  const results: Answer<"cf_list">[] = [];
  for (let cursor: string | null = null, calls = 0; calls < 50; calls += 1) {
    const result = await run(databases({ limit, ...(cursor ? { cursor } : {}) }), context);
    assert.notEqual(result.status, "error", JSON.stringify(result));
    const answer = result as Answer<"cf_list">;
    results.push(answer);
    refs.push(...answer.data!.resources.map((r) => r.ref));
    cursor = answer.coverage.nextCursor;
    if (!cursor) break;
  }
  return { refs, results };
}

test("paging returns every item once, whatever the page size", async () => {
  for (const total of [true, false]) {
    for (const limit of [1, 3, 10, 24, 25, 100]) {
      const { run } = setup(pages(names, total));
      const { refs, results } = await collect(run, limit);
      assert.deepEqual(refs, names.map((_, i) => `db-x${i}`), `limit ${limit}, total ${total}`);
      assert.ok(results.every((r) => r.status === "ok"));
      assert.equal(results.at(-1)?.coverage.complete, true);
    }
  }
});

test("resources that are not assigned are left out", async () => {
  const { run } = setup(pages([...names.slice(0, 2), "00000000-0000-4000-8000-00000000ffff"]));
  const { refs, results } = await collect(run, 100);
  assert.deepEqual(refs, ["db-x0", "db-x1"]);
  assert.ok(!JSON.stringify(results).includes("ffff"));
});

test("a list that changes while it is read is marked", async () => {
  let items = names;
  const { run } = setup((request) => pages(items)(request));
  const first = (await run(databases({ limit: 10 }), manyContext())) as Answer;
  items = names.slice(1);
  const second = (await run(databases({ limit: 10, cursor: first.coverage.nextCursor }), manyContext())) as Answer;
  assert.equal(second.status, "partial");
  assert.deepEqual(second.coverage.gaps, ["source_changed"]);
});

test("a changed page cannot resume from an old intra-page offset", async () => {
  let ordered = names;
  const { run, transport } = setup((request) => pages(ordered)(request));
  const context = manyContext();
  const first = (await run(databases({ limit: 1 }), context)) as Answer<"cf_list">;
  const cursor = first.coverage.nextCursor;
  assert.ok(cursor);
  ordered = [names[1]!, names[0]!, ...names.slice(2)];
  assert.equal(reason(await run(databases({ limit: 1, cursor }), context)), "source_changed");
  assert.equal(transport.requests.length, 2);
  assert.equal(reason(await run(databases({ limit: 100, cursor }), context)), "cursor_invalid");
  assert.equal(transport.requests.length, 2);
});

test("an oversize provider page stops projecting after 1,000 records and can resume", async () => {
  const foreign = { uuid: "00000000-0000-4000-8000-00000000ffff" };
  const rows = [...Array.from({ length: 1_000 }, () => foreign), { uuid: names[0]! }];
  const { run, transport } = setup(() => ok(rows, { total_count: rows.length }));
  const context = manyContext();
  const first = (await run(databases({ limit: 100 }), context)) as Answer<"cf_list">;
  assert.deepEqual([first.status, first.coverage.gaps, first.data!.resources.length], ["partial", ["record_limit"], 0]);
  assert.ok(first.coverage.nextCursor);
  const second = (await run(databases({ limit: 100, cursor: first.coverage.nextCursor }), context)) as Answer<"cf_list">;
  assert.deepEqual([second.status, second.data!.resources.map((item) => item.ref)], ["ok", ["db-x0"]]);
  assert.equal(transport.requests.length, 2);
});

test("an unpaged provider list returns each assigned resource only once", async () => {
  const listed = { id: "worker-a" };
  const { run, transport } = setup(() => ok([listed, listed]));
  const answer = (await run(workers())) as Answer<"cf_list">;
  assert.deepEqual([answer.status, answer.coverage.gaps, answer.data!.resources.map((item) => item.ref)], ["partial", ["source_changed"], ["ref-a"]]);
  assert.equal(transport.requests.length, 1);
});

test("a cursor on an unpaged list binds the scoped values and ignores foreign changes", async () => {
  let foreignUsage = "standard";
  const { run, transport } = setup(() => ok([{ id: "worker-a" }, { id: "worker-second" },
    { id: "unassigned-worker", usage_model: foreignUsage }]));
  const second = { ...RESOURCES[2]!, ref: "ref-second", nativeId: "worker-second", label: "second" };
  const context = demoContext({ resources: [...RESOURCES, second] });
  const first = await run(workers({ page: { limit: 1 } }), context);
  assert.equal(first.status, "ok");
  assert.ok(first.coverage.nextCursor);
  const resumed = workers({ page: { limit: 1, cursor: first.coverage.nextCursor } });
  foreignUsage = "changed";
  assert.equal((await run(resumed, context)).status, "ok");
  assert.equal(reason(await run(resumed, demoContext({ resources: [...RESOURCES, { ...second, label: "changed" }] }))), "source_changed");
  assert.equal(transport.requests.length, 3);
});

test("a fault on a later page keeps the first pages and says so", async () => {
  const { run } = setup((request, index) => (index === 0 ? pages(names)(request) : respond(503, "")));
  const result = (await run(databases({ limit: 25 }), manyContext())) as Answer<"cf_list">;
  // One provider page holds 25 here, so ask for more than one with a list that does not fit.
  assert.equal(result.status, "ok");
  const bigger = [...names, ...Array.from({ length: 100 }, (_, i) => `10000000-0000-4000-8000-${String(i).padStart(12, "0")}`)];
  const next = setup((request, index) => (index === 0 ? pages(bigger)(request) : respond(503, "")));
  const partial = (await next.run(databases({ limit: 100 }), manyContext())) as Answer<"cf_list">;
  assert.equal(partial.status, "partial");
  assert.deepEqual(partial.coverage.gaps, ["later_pages_missing"]);
  assert.equal(partial.data?.resources.length, 25);
  assert.ok(partial.coverage.nextCursor);
});

test("a refusal on a later page fails the whole call", async () => {
  const bigger = Array.from({ length: 150 }, (_, i) => `10000000-0000-4000-8000-${String(i).padStart(12, "0")}`);
  const { run } = setup((request, index) => (index === 0 ? pages(bigger)(request) : respond(403, "")));
  assert.equal(reason(await run(databases({ limit: 100 }), manyContext())), "provider_forbidden");
});

test("a repeated provider cursor ends the list as partial", async () => {
  const { run, transport } = setup(() => ok({ buckets: [] }, { cursor: "same" }));
  const result = (await run({ tool: "cf_list", input: { ...common(), kind: "r2_bucket", page: { limit: 10 } } })) as Answer;
  assert.deepEqual([result.status, result.coverage.gaps, result.coverage.nextCursor], ["partial", ["repeated_cursor"], null]);
  assert.equal(transport.requests.length, 2);
});

test("a list without an end stops after ten pages", async () => {
  const { run, transport } = setup((_, index) => ok({ buckets: [] }, { cursor: `c${index}` }));
  const result = (await run({ tool: "cf_list", input: { ...common(), kind: "r2_bucket", page: { limit: 10 } } })) as Answer;
  assert.deepEqual(result.coverage.gaps, ["page_limit"]);
  assert.equal(transport.requests.length, 10);
});

test("the request budget of the authorization is a hard limit", async () => {
  const { run, transport } = setup((_, index) => ok({ buckets: [] }, { cursor: `c${index}` }), { policy: new DemoPolicy({ maxCostUnits: 3 }) });
  const result = (await run({ tool: "cf_list", input: { ...common(), kind: "r2_bucket", page: { limit: 10 } } })) as Answer;
  assert.deepEqual(result.coverage.gaps, ["later_pages_missing"]);
  assert.equal(transport.requests.length, 3);
});

test("cursors work only for the same caller, scope and filter, and only for ten minutes", async (t) => {
  const { run, clock, transport } = setup(pages(names));
  const first = (await run(databases({ limit: 10 }), manyContext())) as Answer;
  const cursor = first.coverage.nextCursor!;
  assert.ok(!Buffer.from(cursor, "base64url").toString("latin1").includes("skip"));
  const flipped = (cursor[5] === "A" ? "B" : "A");
  const cases: readonly [string, unknown, ReturnType<typeof demoContext>][] = [
    ["other caller", databases({ limit: 10, cursor }), manyContext({ principal: { kind: "agent", alias: "agent-z" } })],
    ["other project", databases({ limit: 10, cursor }), manyContext({ project: "demo-z" })],
    ["other policy", databases({ limit: 10, cursor }), manyContext({ policyRevision: "policy-2" })],
    ["other kind", workers({ page: { limit: 10, cursor } }), manyContext()],
    ["other limit", databases({ limit: 11, cursor }), manyContext()],
    ["changed", databases({ limit: 10, cursor: cursor.slice(0, 5) + flipped + cursor.slice(6) }), manyContext()],
    ["cut", databases({ limit: 10, cursor: cursor.slice(0, 20) }), manyContext()],
  ];
  const before = transport.requests.length;
  for (const [name, request, context] of cases) {
    await t.test(name, async () => assert.equal(reason(await run(request, context)), "cursor_invalid"));
  }
  // The unpaged Worker list is read before its cursor is opened, which costs one read and gives nothing away.
  assert.ok(transport.requests.length - before <= 1);
  clock.advance(600_000 - 1);
  assert.equal(reason(await run(databases({ limit: 10, cursor }), manyContext())), "ok");
  clock.advance(1);
  assert.equal(reason(await run(databases({ limit: 10, cursor }), manyContext())), "cursor_expired");
});

test("calls that run at the same time do not mix", async () => {
  const { run } = setup(good, { budget: new MemoryBudget(1_000_000) });
  const ids = Array.from({ length: 200 }, (_, i) => `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`);
  const results = await Promise.all(ids.map((requestId, i) => run(summary({ requestId, ref: i % 2 ? "ref-a" : "ref-z" }))));
  results.forEach((result, i) => {
    assert.equal(result.requestId, ids[i]);
    assert.equal(reason(result), i % 2 ? "ok" : "resource_not_assigned");
  });
});

test("a declared final page needs no speculative request", async () => {
  const { run, transport } = setup((_, index) =>
    index === 0 ? ok([{ uuid: names[0]! }], { page: 1, total_pages: 1 }) : respond(503, ""));
  const result = await run(databases({ limit: 10 }), manyContext()) as Answer<"cf_list">;
  assert.deepEqual([result.status, result.coverage.complete, transport.requests.length], ["ok", true, 1]);
  assert.deepEqual(result.data?.resources.map((item) => item.ref), ["db-x0"]);
});

test("a page number that disagrees with the request is a retryable incomplete response", async () => {
  const { run, transport } = setup((_, index) => ok([{ uuid: names[index]! }], { page: 2, total_count: 1 }));
  assert.equal(reason(await run(databases({ limit: 10 }), manyContext())), "response_interrupted");
  assert.equal(transport.requests.length, 3);
});

test("overlap on the continuation boundary is withheld without another fetch of the old page", async () => {
  const { run, transport } = setup((_, index) =>
    index === 0 ? ok([{ uuid: names[0]! }], { page: 1, total_pages: 2 }) :
      ok([{ uuid: names[0]! }, { uuid: names[1]! }], { page: 2, total_pages: 2 }));
  const context = manyContext();
  const first = await run(databases({ limit: 1 }), context) as Answer<"cf_list">;
  assert.deepEqual(first.data?.resources.map((item) => item.ref), ["db-x0"]);
  const cursor = first.coverage.nextCursor;
  assert.ok(cursor);
  const resumed = await run(databases({ limit: 1, cursor }), context) as Answer<"cf_list">;
  assert.deepEqual([resumed.status, resumed.coverage.gaps, transport.requests.length], ["partial", ["source_changed"], 2]);
  assert.deepEqual(resumed.data?.resources.map((item) => item.ref), ["db-x1"]);
  assert.equal(resumed.coverage.nextCursor, null);
});

test("a response can tighten rates while another request waits for credentials", async () => {
  let entered!: () => void;
  let release!: () => void;
  const waiting = new Promise<void>((resolve) => { entered = resolve; });
  const held = new Promise<void>((resolve) => { release = resolve; });
  let calls = 0;
  const { run, transport } = setup(
    () => respond(200, JSON.stringify({ success: true, result: WORKER_SETTINGS }), { ratelimit: '"default";r=0;t=60' }),
    { credentials: { headersFor: async () => {
      if (++calls === 1) {
        entered();
        await held;
      }
      return {};
    } } },
  );
  const first = run(summary());
  await waiting;
  try {
    assert.equal(reason(await run(summary())), "ok");
  } finally {
    release();
  }
  assert.equal(reason(await first), "rate_limited");
  assert.equal(transport.requests.length, 1);
});

test("a long provider token that cannot fit in a public continuation leaves the result partial", async () => {
  const item = { name: "bucket-a" };
  const ctx = demoContext();
  const { run, transport } = setup(() => ok({ buckets: [item] }, { cursor: "c".repeat(3500) }));
  const result = await run({ tool: "cf_list", input: { ...common(), kind: "r2_bucket", page: { limit: 1 } } }, ctx) as Answer<"cf_list">;
  assert.equal(transport.requests.length, 1);
  assert.equal(result.status, "partial");
  assert.ok(result.coverage.gaps.includes("later_pages_missing"));
  assert.equal(result.coverage.nextCursor, null);
  assert.equal(result.data?.resources.length, 1);
});

test("inconsistent final totals remain partial without probing past the declared last page", async () => {
  const { run, transport } = setup(() => ok([{ uuid: names[0]! }], { page: 1, total_pages: 1, total_count: 2 }));
  const result = await run(databases({ limit: 10 }), manyContext()) as Answer<"cf_list">;
  assert.deepEqual([result.status, result.coverage.gaps, transport.requests.length], ["partial", ["source_changed"], 1]);
});

test("a known rate wait beyond the deadline skips the credential port", async () => {
  let credentials = 0;
  const { run, transport } = setup(
    () => respond(200, JSON.stringify({ success: true, result: WORKER_SETTINGS }), { ratelimit: '"default";r=0;t=60' }),
    { credentials: { headersFor: async () => {
      credentials += 1;
      return {};
    } } },
  );
  assert.equal(reason(await run(summary())), "ok");
  assert.equal(reason(await run(summary({ deadlineMs: 1_000 }))), "rate_limited");
  assert.equal(credentials, 1);
  assert.equal(transport.requests.length, 1);
});

test("a declared page count changing during traversal leaves coverage partial", async () => {
  const { run, transport } = setup((_, index) =>
    ok(index < 2 ? [{ uuid: names[index]! }] : [], { page: index + 1, total_pages: index === 0 ? 3 : 2 }));
  const result = await run(databases({ limit: 10 }), manyContext()) as Answer<"cf_list">;
  assert.deepEqual([result.status, result.coverage.gaps, transport.requests.length], ["partial", ["source_changed"], 2]);
  assert.deepEqual(result.data?.resources.map((item) => item.ref), ["db-x0", "db-x1"]);
});
