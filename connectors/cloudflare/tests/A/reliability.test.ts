/** What the connector does when the provider, the credential or a handler misbehaves. The rule is the same: refuse, then send nothing more. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { createConnector, OPERATIONS } from "../../index.ts";
import type { Answer, HandlerScope, Json, Ports, ProviderResponse, Result, ToolHandlers } from "../../index.ts";
import { REFUSED_QUERY } from "../../registry/registry.ts";
import { multipartBody } from "../../transport/providers/multipart.ts";
import { readRest } from "../../transport/providers/rest.ts";
import type { BuildInput } from "../../transport/providers/types.ts";
import { common, demoContext, demoPorts, DemoPolicy, foreignContext, ManualClock, MemoryJournal, MockTransport, ok, respond, WORKER_SETTINGS } from "../../testing.ts";

const reason = (result: Result) => (result.status === "error" ? result.error.reason : result.status);
const summary = (over: object = {}) => ({ tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "summary", ...over } });
const databases = (page: object = { limit: 100 }) => ({ tool: "cf_list", input: { ...common(), kind: "d1_database", page } });
const metrics = { tool: "cf_metrics", input: { ...common(), metric: "requests", refs: ["ref-a"], window: { start: "2026-01-01T00:00:00Z", end: "2026-01-01T01:00:00Z" }, bucketSeconds: 3600, page: { limit: 10 } } };
function setup(reply: ConstructorParameters<typeof MockTransport>[0], over: Partial<Ports> = {}, config: object = {}) {
  const transport = new MockTransport(reply);
  const ports = demoPorts(transport, over);
  const connector = createConnector({ clock: new ManualClock(8_000), ...config });
  return { transport, ports, run: (request: unknown, context = demoContext()) => connector.invoke(context, request, ports) };
}
/** A handler that ignores every refusal and tries again. */
const stubborn = (first: (scope: HandlerScope) => Promise<unknown>): ToolHandlers => ({
  cf_inspect: async (_, scope) => {
    const target = scope.targets[0]!;
    await first(scope).catch(() => undefined);
    for (let i = 0; i < 3; i += 1) await scope.gateway.read("workers.settings.get", { target }).catch(() => undefined);
    return { data: { resource: { ref: target.ref, kind: target.kind, label: target.label, revision: null }, view: "summary", fields: [], items: [], edges: [] } };
  },
});

test("nothing is sent after a denied request, even when the handler carries on", async (t) => {
  const read = ({ gateway, targets }: HandlerScope) => gateway.read("workers.settings.get", { target: targets[0]! });
  const cases: Readonly<Record<string, { reply?: ProviderResponse; first: (scope: HandlerScope) => Promise<unknown>; before: number }>> = {
    "expired credential": { reply: respond(401, ""), first: read, before: 1 },
    "missing permission": { reply: respond(403, ""), first: read, before: 1 },
    "expired credential in HTTP 200": { reply: respond(200, '{"success":false,"errors":[{"code":10000,"message":"Authentication error"}],"result":null}'), first: read, before: 1 },
    "a foreign resource": { first: ({ gateway }) => gateway.read("workers.settings.get", { target: foreignContext().resources[1]! }), before: 0 },
    "a copy of an own resource": { first: ({ gateway, targets }) => gateway.read("workers.settings.get", { target: { ...targets[0]! } }), before: 0 },
    "an operation of another tool, off by default": { first: ({ gateway, targets }) => gateway.mutate("workers.settings.get", { target: targets[0]!, observedDigest: "0".repeat(64) }), before: 0 },
  };
  for (const [name, { reply, first, before }] of Object.entries(cases)) {
    await t.test(name, async () => {
      const { run, transport } = setup(() => reply ?? ok(WORKER_SETTINGS), { handlers: stubborn(first) });
      await run(summary());
      // The last case is a mistake of the handler and no refusal, so its own reads may go on.
      assert.equal(transport.requests.length, name.startsWith("an operation") ? 3 : before);
    });
  }
  await t.test("authorization withdrawn between two reads", async () => {
    const policy = new DemoPolicy();
    const { run, transport } = setup(() => ok(WORKER_SETTINGS), { policy, handlers: stubborn(async (scope) => { await read(scope); policy.revoked = true; }) });
    assert.equal(reason(await run(summary())), "scope_revoked");
    assert.equal(transport.requests.length, 1);
    policy.revoked = false;
  });
  await t.test("authorization withdrawn and given back", async () => {
    const policy = new DemoPolicy();
    const { run, transport } = setup(() => ok(WORKER_SETTINGS), {
      policy, handlers: stubborn(async (scope) => { policy.revoked = true; await read(scope).catch(() => undefined); policy.revoked = false; }),
    });
    await run(summary());
    assert.equal(transport.requests.length, 0, "a refusal holds for the whole call");
  });
  for (const [name, request, context] of [
    ["an unknown tool", { tool: "cf_request", input: { ...common(), url: "https://api.cloudflare.com" } }, demoContext()],
    ["an unsupported view", summary({ view: "objects" }), demoContext()],
    ["a missing capability", databases(), demoContext({ capabilities: [] })],
  ] as const) {
    await t.test(name, async () => {
      const { run, transport } = setup(() => ok([]));
      assert.equal((await run(request, context)).status, "error");
      assert.equal(transport.requests.length, 0);
    });
  }
});

test("an answer that breaks the reviewed schema is refused and not guessed", async () => {
  const answers: Readonly<Record<string, ProviderResponse>> = {
    "a list where an object was": ok([]), "no envelope": respond(200, "[]"), "success as text": respond(200, '{"success":"true","result":{}}'), "no result": respond(200, '{"success":true}'),
    HTML: respond(200, "<html></html>", { "content-type": "text/html" }), "broken text": respond(200, new Uint8Array([0x7b, 0xff])), "a hidden prototype": respond(200, '{"success":true,"result":{"__proto__":{"x":1}}}'),
  };
  for (const [name, answer] of Object.entries(answers)) {
    const { run, transport } = setup([answer]);
    assert.equal(reason(await run(summary())), "provider_schema_changed", name);
    assert.equal(transport.requests.length, 1, `${name}: another try cannot help`);
  }
});

test("an operation that changed upstream is not used", async () => {
  const { run, transport } = setup(() => ok(WORKER_SETTINGS), {}, { quarantined: new Set(["workers.settings.get"]) });
  assert.equal(reason(await run(summary())), "operation_quarantined");
  assert.equal(transport.requests.length, 0);
});

test("a list that ends early never counts as complete", async (t) => {
  const page = (count: number, total: number) => ok(Array.from({ length: count }, (_, i) => ({ uuid: `x${i}` })), { total_count: total });
  await t.test("a later page fails for good", async () => {
    const { run } = setup((_, index) => (index === 0 ? page(100, 250) : respond(503, "")));
    const result = (await run(databases())) as Answer;
    assert.deepEqual([result.status, result.coverage.complete, result.coverage.gaps], ["partial", false, ["later_pages_missing"]]);
    assert.ok(result.coverage.nextCursor, "the reader can go on from here");
  });
  await t.test("the credential expires on a later page", async () => {
    const { run, transport } = setup((_, index) => (index === 0 ? page(100, 250) : respond(401, "")));
    assert.equal(reason(await run(databases())), "provider_unauthenticated");
    assert.equal(transport.requests.length, 2);
  });
  await t.test("retries are counted for the whole call", async () => {
    // Every page fails twice before it answers. The sixth retry is the last.
    const { run, transport } = setup((_, index) => (index % 3 === 2 ? page(100, 2000) : respond(503, "")));
    const result = (await run(databases())) as Answer;
    assert.deepEqual(result.coverage.gaps, ["later_pages_missing"]);
    assert.equal(transport.requests.length, 10);
  });
  await t.test("a list without paging arguments says that there is more", () => {
    const operation = OPERATIONS.get("workers.domains.list")!;
    const input = { operation, page: { size: 0, at: null } } as unknown as BuildInput;
    const read = (info: Json) => readRest(input, { headers: { "content-type": "application/json" }, body: Buffer.from(JSON.stringify({ success: true, result: [{ id: "a" }], result_info: info })) }).gaps;
    assert.deepEqual(read({ total_count: 1, total_pages: 1 }), []);
    assert.deepEqual(read({ total_count: 40 }), ["later_pages_missing"]);
    assert.deepEqual(read({ total_pages: 2 }), ["later_pages_missing"]);
  });
});

test("a GraphQL answer with errors is partial with rows and a refusal without them", async () => {
  const rows = [{ sum: { requests: 1, errors: 0, subrequests: 0 }, avg: { sampleInterval: 1 }, quantiles: { cpuTimeP50: 1, cpuTimeP99: 1 }, dimensions: { datetime: "2026-01-01T00:00:00Z", status: "success" } }];
  const body = (data: Json, errors: Json) => () => respond(200, JSON.stringify({ data, errors }));
  const scoped = (list: Json): Json => ({ viewer: { accounts: [{ workersInvocationsAdaptive: list }] } });
  const seen: (readonly string[])[] = [];
  const handlers: ToolHandlers = {
    cf_metrics: async (input, { gateway, targets }) => {
      seen.push((await gateway.read("graphql.workers.invocations", { target: targets[0]!, body: input.window })).gaps);
      throw new Error("enough");
    },
  };
  for (const [reply, expected] of [
    [body(scoped(rows), [{ message: "one node failed" }]), "internal"], [body(scoped(null), [{ message: "rate limiter budget depleted" }]), "rate_limited"],
    [body(null, [{ message: "not authorized for that account" }]), "provider_forbidden"], [body(scoped(null), null), "provider_schema_changed"],
    [body(null, [{ message: 'unknown field "sampleInterval"' }]), "provider_schema_changed"],
  ] as const) {
    assert.equal(reason(await setup(reply, { handlers }).run(metrics)), expected);
  }
  assert.deepEqual(seen, [["provider_partial"]]);
});

test("the journal keeps status and code of a refusal, and never its text", async () => {
  const errors = [{ code: 9109, message: "token cf-secret-text is not valid" }, { code: "x" }, { code: 7003 }];
  const { run, ports } = setup(() => respond(403, JSON.stringify({ success: false, errors })));
  const result = await run(summary());
  const record = (ports.journal as MemoryJournal).records.at(-1);
  assert.deepEqual(record?.provider, { status: 403, codes: [9109, 7003] });
  assert.ok(!JSON.stringify([result, record]).includes("cf-secret-text"));
  for (const body of ["x".repeat(20_000), "not json", ""]) {
    const other = setup(() => respond(400, body));
    await other.run(summary());
    assert.deepEqual((other.ports.journal as MemoryJournal).records.at(-1)?.provider, { status: 400, codes: [] });
  }
});

test("deletions that Cloudflare answers in a shorter form are understood", () => {
  const read = (id: string, body: string) => readRest({ operation: OPERATIONS.get(id)!, page: null } as unknown as BuildInput, { headers: { "content-type": "application/json" }, body: Buffer.from(body) }).value;
  assert.deepEqual(read("dns.records.delete", '{"result":{"id":"x"}}'), { id: "x" });
  assert.equal(read("queues.delete", '{"success":true,"errors":[],"messages":[]}'), null);
  assert.throws(() => read("dns.records.delete", '{"success":false,"errors":[],"result":null}'));
  assert.throws(() => read("dns.records.delete", "{}"));
  assert.throws(() => read("queues.delete", '{"errors":[]}'));
  assert.throws(() => read("workers.routes.delete", '{"success":true}'));
});

test("arguments that switch off the provider's own checks do not exist here", () => {
  for (const [id, names] of Object.entries(REFUSED_QUERY)) for (const name of names) assert.ok(!OPERATIONS.get(id)!.query.has(name), `${id} ${name}`);
  assert.ok(OPERATIONS.get("workers.versions.create")!.query.has("bindings_inherit"));
});

test("an upload cannot carry a Durable Object lifecycle change or inherit from an older version", () => {
  const upload = (metadata: Json) => () => multipartBody("workers.versions.create", { metadata, files: [] });
  assert.throws(upload({ migrations: { new_tag: "v2" } }), /not supported/);
  assert.throws(upload({ exports: {} }), /not supported/);
  assert.throws(upload({ bindings: [{ type: "inherit", name: "DB", version_id: "00000000-0000-4000-8000-000000000001" }] }), /not supported/);
  upload({ bindings: [{ type: "inherit", name: "DB", version_id: "latest" }, { type: "inherit", name: "KV" }] })();
  assert.throws(() => multipartBody("workers.settings.edit", { settings: { migrations: {} } }), /not supported/);
});
