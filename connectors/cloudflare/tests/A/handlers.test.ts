import assert from "node:assert/strict";
import { test } from "node:test";
import { createConnector, digest as digestOf, OPERATIONS } from "../../index.ts";
import { LIST } from "../../registry/tuples.ts";
import type { Answer, HandlerScope, Json, ResourceBinding, Result, ToolHandlers } from "../../index.ts";
import {
  ACCOUNT_ID, common, DEMO_PLAN, demoContext, demoPorts, DemoPolicy, foreignContext, FOREIGN_ACCOUNT_ID, ManualClock, MemoryJournal, MockTransport, ok, RESOURCES,
} from "../../testing.ts";

const connector = createConnector({ clock: new ManualClock() });
const reason = (result: Result) => (result.status === "error" ? result.error.reason : result.status);
const list = (over: object) => ({ tool: "cf_list", input: { ...common(), page: { limit: 10 }, ...over } });
const secondAccount: ResourceBinding = { ...RESOURCES[0]!, ref: "acct-c", nativeId: FOREIGN_ACCOUNT_ID, accountId: FOREIGN_ACCOUNT_ID };

test("trace: a Pages inventory read passes every layer once", async () => {
  const transport = new MockTransport([ok([{ name: "site-a" }, { name: "someone-elses-site" }], { total_count: 2 })]);
  const policy = new DemoPolicy();
  const ports = demoPorts(transport, { policy });
  const result = (await connector.invoke(demoContext(), list({ kind: "pages_project" }), ports)) as Answer<"cf_list">;
  assert.deepEqual(result.data, { resources: [{ ref: "site-a", kind: "pages_project", label: "site-a", revision: null }] });
  assert.equal(transport.requests[0]?.url, `https://api.cloudflare.com/client/v4/accounts/${ACCOUNT_ID}/pages/projects?per_page=10`);
  assert.equal(policy.authorizations, 1);
  const [decision, outcome] = (ports.journal as MemoryJournal).records;
  assert.deepEqual([decision?.operations, decision?.costUnits], [["pages.projects.list"], 0]);
  assert.deepEqual([outcome?.outcome, outcome?.costUnits], ["ok", 1]);
  assert.ok(!JSON.stringify(result).includes("someone-elses-site"));
});

test("trace: a release without an approval stops at policy", async () => {
  const transport = new MockTransport([]);
  const ports = demoPorts(transport, { handlers: { cf_deploy: () => assert.fail("reached") } });
  const planDigest = digestOf(DEMO_PLAN);
  const input = { ...common(), planDigest, bundleDigest: planDigest, approvalRef: "approval-1", idempotencyKey: "key-0123456789abcdef" };
  assert.equal(reason(await connector.invoke(demoContext({ capabilities: ["D"] }), { tool: "cf_deploy", input }, ports)), "approval_required");
  assert.equal(transport.requests.length, 0);
  assert.deepEqual((ports.journal as MemoryJournal).records.map((r) => [r.phase, r.decision, r.reason]), [["outcome", "deny", "approval_required"]]);
});

test("a name that fits two accounts is an error, never a default", async () => {
  const context = demoContext({ resources: [...RESOURCES, secondAccount] });
  const transport = new MockTransport(() => ok([{ id: "worker-a" }]));
  assert.equal(reason(await connector.invoke(context, list({ kind: "worker" }), demoPorts(transport))), "request_malformed");
  assert.equal(transport.requests.length, 0);
  const named = (await connector.invoke(context, list({ kind: "worker", parentRef: "acct-c" }), demoPorts(transport))) as Answer<"cf_list">;
  assert.deepEqual(named.data?.resources, [], "worker-a of the first account must not appear for the second");
  const other = (await connector.invoke(foreignContext(), list({ kind: "worker" }), demoPorts(transport))) as Answer<"cf_list">;
  assert.deepEqual(other.data?.resources.map((r) => r.ref), ["ref-b"]);
});

test("capabilities come from the host and need no request", async () => {
  const transport = new MockTransport([]);
  const page = { limit: 1 };
  const request = { tool: "cf_capabilities", input: { ...common(), page } };
  const first = (await connector.invoke(demoContext(), request, demoPorts(transport))) as Answer<"cf_capabilities">;
  assert.deepEqual(first.data?.profiles.map((p) => [p.ref, p.actions]), [["acct-a", ["read", "plan"]]]);
  const cursor = first.coverage.nextCursor;
  const next = { ...request, input: { ...request.input, page: { limit: 1, cursor } } };
  const second = (await connector.invoke(demoContext(), next, demoPorts(transport))) as Answer<"cf_capabilities">;
  assert.deepEqual([second.data?.profiles[0]?.ref, second.coverage.complete], ["zone-a", true]);
  const changed = demoContext({ resources: [...RESOURCES, secondAccount] });
  assert.equal(reason(await connector.invoke(changed, next, demoPorts(transport))), "source_changed");
  assert.equal(transport.requests.length, 0);
});

test("identity: active or not, without a claim about scopes", async () => {
  const request = { tool: "cf_verify_identity", input: common() };
  const run = async (value: Json) => connector.invoke(demoContext(), request, demoPorts(new MockTransport([ok(value)])));
  const good = (await run({ id: "f".repeat(32), status: "active", expires_on: "2026-06-01T00:00:00Z" })) as Answer<"cf_verify_identity">;
  assert.deepEqual(good.data, { active: true, expiresAt: "2026-06-01T00:00:00Z", verifiedScopes: [], unknownScopes: ["R", "S", "P"] });
  assert.equal(((await run({ status: "disabled" })) as Answer<"cf_verify_identity">).data?.active, false);
  assert.equal(reason(await run({})), "provider_schema_changed");
});

test("a binding to something unassigned is shown without its identity", async () => {
  const transport = new MockTransport([ok({ bindings: [{ type: "kv_namespace", name: "KV", namespace_id: "e".repeat(32) }, { type: "plain_text", name: "MODE", text: "hush" }] })]);
  const request = { tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "bindings" } };
  const result = (await connector.invoke(demoContext(), request, demoPorts(transport))) as Answer<"cf_inspect">;
  assert.deepEqual([result.status, result.coverage.gaps], ["partial", ["binding_target_not_assigned"]]);
  assert.ok(!/hush|eeee/.test(JSON.stringify(result)));
});

test("a peer's handler cannot leave its call", async (t) => {
  const summary = { tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "summary" } };
  const run = async (work: (scope: HandlerScope) => Promise<unknown>) => {
    const transport = new MockTransport(() => ok({}));
    const handlers = { cf_inspect: async (_: unknown, scope: HandlerScope) => work(scope) } as ToolHandlers;
    return { result: await connector.invoke(demoContext(), summary, demoPorts(transport, { handlers })), transport };
  };
  const target = RESOURCES[2]!;
  const cases: readonly [string, (scope: HandlerScope) => Promise<unknown>, string][] = [
    ["own resource object", ({ gateway }) => gateway.read("workers.settings.get", { target }), "resource_not_assigned"],
    ["identity in the path", ({ gateway, targets }) => gateway.read("workers.settings.get", { target: targets[0]!, path: { script_name: "worker-b" } }), "request_malformed"],
    ["resource of another kind", ({ gateway, resolve }) => gateway.read("workers.settings.get", { target: resolve("queue-a")! }), "request_malformed"],
    ["change through a read tool", ({ gateway, targets }) => gateway.mutate("workers.settings.edit", { target: targets[0]!, observedDigest: "0".repeat(64), body: {} }), "unsupported_operation"],
    ["data of the wrong shape", async () => ({ data: { anything: 1 } }), "output_invalid"],
    ["exception with a secret", async () => { throw new Error("Bearer abcdefghijklmnopqrstuvwxyz"); }, "internal"],
  ];
  for (const [name, work, expected] of cases) {
    await t.test(name, async () => {
      const { result, transport } = await run(work);
      assert.equal(reason(result), expected);
      assert.equal(transport.requests.length, 0);
      assert.ok(!JSON.stringify(result).includes("Bearer"));
    });
  }
  await t.test("gateway after the end", async () => {
    let kept: HandlerScope | undefined;
    const { transport } = await run(async (scope) => { kept = scope; return { data: {} }; });
    await assert.rejects(kept!.gateway.read("workers.settings.get", { target: kept!.targets[0]! }));
    assert.equal(transport.requests.length, 0);
  });
});

test("text that hides or reorders characters is shown safely and cannot block a read", async () => {
  const name = "a\u202eb\u200bc\u0007d";
  const transport = new MockTransport([ok({ bindings: [{ type: "plain_text", name }, { type: "plain_text", name: "GOOD" }] })]);
  const result = (await connector.invoke(demoContext(), { tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "bindings" } }, demoPorts(transport))) as Answer<"cf_inspect">;
  assert.equal(result.status, "ok");
  assert.deepEqual(result.data?.items.map((item) => item.label), ["a\ufffdb\ufffdc\ufffdd", "GOOD"]);
});

test("seven more kinds have a summary, which leaves out what the caller may not know", async (t) => {
  const answers: Readonly<Record<string, readonly [Json, Json]>> = {
    worker_domain: [{ id: "native-x", hostname: "app.example.com", service: "hidden-name", environment: "production", enabled: true, cert_id: "hidden-name" }, { hostname: "app.example.com", environment: "production", enabled: true }],
    do_namespace: [{ id: "native-x", class: "Room", script: "hidden-name", use_sqlite: true }, { className: "Room", usesSqlite: true }],
    vectorize_index: [{ name: "native-x", created_on: "2026-01-01T00:00:00Z", config: { dimensions: 768, metric: "cosine", preset: "hidden-name" } }, { createdAt: "2026-01-01T00:00:00Z", dimensions: 768, metric: "cosine" }],
    ai_gateway: [{ id: "native-x", cache_ttl: null, collect_logs: true, store_id: "hidden-name", stripe: { authorization: "hidden-name" } }, { collectsLogs: true, cacheTtl: null }],
    workflow: [{ name: "native-x", id: "other", class_name: "Report", script_name: "hidden-name", instances: { running: 1 } }, { className: "Report" }],
    gateway_rule: [{ id: "native-x", action: "block", enabled: true, precedence: 3, traffic: "hidden-name", identity: "hidden-name" }, { action: "block", enabled: true, precedence: 3 }],
    api_operation: [{ operation_id: "native-x", method: "GET", endpoint: "/v1/{id}", host: "api.example.com", features: { thresholds: "hidden-name" } }, { method: "GET", endpoint: "/v1/{id}", host: "api.example.com" }],
  };
  for (const [kind, [item, wanted]] of Object.entries(answers)) {
    await t.test(kind, async () => {
      const near = RESOURCES.find((each) => each.kind === (kind === "api_operation" ? "zone" : "account"))!;
      const context = demoContext({ resources: [...RESOURCES, { ...near, ref: "thing-a", kind: kind as ResourceBinding["kind"], label: "thing-a", nativeId: "native-x", parentRef: near.ref }] });
      const run = async (items: Json) => {
        const wrapped = OPERATIONS.get(LIST[kind as keyof typeof LIST].operations[0]!)!.itemsKey;
        const transport = new MockTransport(() => ok(wrapped ? { [wrapped]: items } : items, { total_count: (items as Json[]).length, page: 1 }));
        return connector.invoke(context, { tool: "cf_inspect", input: { ...common(), ref: "thing-a", view: "summary" } }, demoPorts(transport));
      };
      const found = (await run([item])) as Answer<"cf_inspect">;
      assert.equal(found.status, "ok", JSON.stringify(found));
      assert.deepEqual(Object.fromEntries(found.data!.fields.map(({ name, value }) => [name, value])), wanted);
      assert.ok(!JSON.stringify(found).includes("hidden-name"));
      assert.equal(reason(await run([])), "provider_not_found");
    });
  }
});

test("kinds without their own endpoint get a summary from their list", async () => {
  const request = { tool: "cf_inspect", input: { ...common(), ref: "bucket-a", view: "summary" } };
  const run = (buckets: Json, cursor = "") => {
    const transport = new MockTransport((_, index) => ok({ buckets }, { cursor: cursor && `${cursor}${index}` }));
    return connector.invoke(demoContext(), request, demoPorts(transport));
  };
  const found = (await run([{ name: "other" }, { name: "bucket-a", location: "WEUR" }])) as Answer<"cf_inspect">;
  assert.deepEqual(found.data?.fields, [{ name: "location", value: "WEUR" }]);
  assert.equal(reason(await run([{ name: "other" }])), "coverage_incomplete", "the bucket may be in a jurisdiction that this list leaves out");
  assert.equal(reason(await run([{ name: "other" }], "more")), "coverage_incomplete", "an unfinished list proves nothing");
});
