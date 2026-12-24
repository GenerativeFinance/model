/**
 * Checks against the other sessions' independent work. Each one is skipped, and says so, while that work is not in this
 * tree. The simulator was written by session F from the same issues, so it checks our requests with a second reading.
 */
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { test } from "node:test";
import { createConnector, OPERATIONS } from "../../index.ts";
import type { Answer, Kind, ResourceBinding, Result, TransportPort } from "../../index.ts";
import { common, demoContext, demoPorts, DemoPolicy, ManualClock } from "../../testing.ts";

const root = new URL("../../", import.meta.url);
const load = async (path: string): Promise<Record<string, any>> => import(new URL(path, root).href);
const without = (path: string) => (existsSync(new URL(path, root)) ? false : `unavailable: ${path} is not in this tree`);

interface Row { readonly method: string; readonly path: string; readonly permission: string | null }
const keyOf = ({ method, path }: Row) =>
  `${method} ${path.replace(/^Z(?=\/|$)/, "/zones/{}").replace(/^A(?=\/|$)/, "/accounts/{}").replace(/\{[^}]*\}/g, "{}")}`;
const mine = Map.groupBy([...OPERATIONS.values()].filter((o) => o.audience === "rest"), keyOf);
/** Operations of another register that ours lacks, or for which it names another permission. */
const differences = (rows: readonly (readonly [string, Row])[]) =>
  rows.flatMap(([id, row]) => {
    const same = mine.get(keyOf(row));
    if (!same) return [`${id}: not in the registry`];
    const permission = row.permission === "unconfirmed" ? null : row.permission;
    return same.some((o) => o.permission === permission) ? [] : [`${id}: ${permission} instead of ${same.map((o) => o.permission).join(" or ")}`];
  });

test("session C's expectations match the registry", { skip: without("inventory/operations.ts") }, async () => {
  const { OPERATIONS: theirs } = await load("inventory/operations.ts");
  assert.deepEqual(differences(Object.entries(theirs as Record<string, Row>).filter(([, o]) => o.path.startsWith("/") || /^[AZ](\/|$)/.test(o.path))), []);
});

test("session F's simulator has the registry's operations", { skip: without("simulator/operations.ts") }, async () => {
  const { OPERATIONS: theirs } = await load("simulator/operations.ts");
  assert.equal(theirs.length, 85);
  assert.deepEqual(differences((theirs as (Row & { id: string })[]).map((o) => [o.id, o] as const)), []);
});

const simulator = without("simulator/provider.ts");
async function simulated(scenario: string) {
  const [{ SimulatedProvider }, world, { SCENARIOS, coverageToken }] = await Promise.all([load("simulator/provider.ts"), load("simulator/world.ts"), load("simulator/fixtures.ts")]);
  const provider = new SimulatedProvider(SCENARIOS[scenario]);
  const token: string = coverageToken(provider);
  const { ACCOUNT, ZONE, fakeId, fakeUuid } = world;
  const id = (name: string) => fakeId(`a:${name}`) as string;
  const uuid = (name: string) => fakeUuid(`a:${name}`) as string;
  const zoned = { zoneId: ZONE.a as string, parentRef: "zone-a" };
  const make = (ref: string, kind: Kind, nativeId: string, over: Partial<ResourceBinding> = {}): ResourceBinding => ({
    ref, kind, nativeId, label: ref, revision: null, profile: "demo-dev", env: "dev", parentRef: "acct-a", accountId: ACCOUNT.a, zoneId: null, ...over,
  });
  const resources = [
    make("acct-a", "account", ACCOUNT.a), make("zone-a", "zone", ZONE.a, zoned), make("ref-a", "worker", "worker-a"),
    make("queue-a", "queue", id("queue"), { otherIds: { name: "queue-a" } }), make("db-a", "d1_database", uuid("db")), make("site-a", "pages_project", "pages-a"),
    make("bucket-a", "r2_bucket", "bucket-a"), make("kv-a", "kv_namespace", id("kv")), make("domain-a", "worker_domain", id("domain")),
    make("route-a", "worker_route", id("route"), zoned), make("do-a", "do_namespace", id("do")), make("index-a", "vectorize_index", "index-a"),
    make("model-a", "ai_model", id("model")), make("gateway-a", "ai_gateway", "gateway-a"), make("flow-a", "workflow", "workflow-a"),
    make("dns-www", "dns_record", id("dns-www"), zoned), make("dns-api", "dns_record", id("dns-api"), zoned), make("dns-old", "dns_record", id("dns-old"), zoned),
    make("waf-a", "zone_ruleset", id("waf"), zoned), make("acl-a", "account_ruleset", id("acl")), make("app-a", "access_app", uuid("app")),
    make("staff-a", "access_policy", uuid("policy")), make("rule-a", "gateway_rule", uuid("gateway-rule")), make("op-a", "api_operation", uuid("operation"), zoned),
  ];
  const transport: TransportPort = {
    integration: "mock",
    send: async ({ method, url, headers, body }, signal) => {
      const reply = await provider.send({ method, url, token, headers, ...(body ? { body } : {}), signal });
      return { status: reply.status, headers: reply.headers, body: (async function* () { yield reply.body as Uint8Array; })() };
    },
  };
  const ports = demoPorts(transport, { policy: new DemoPolicy() });
  const connector = createConnector({ clock: new ManualClock(20_000) });
  const context = demoContext({ resources });
  return { provider, resources, run: (tool: string, input: object): Promise<Result> => connector.invoke(context, { tool, input: { ...common({ deadlineMs: 30_000 }), ...input } }, ports) };
}

test("every kind can be listed from the simulator", { skip: simulator }, async (t) => {
  const { resources, run } = await simulated("healthy");
  const off = new Set<Kind>(["account", "registration", "container"]);
  const zoneKinds = new Set<Kind>(["worker_route", "dns_record", "zone_ruleset", "api_operation"]);
  for (const kind of new Set(resources.map((r) => r.kind))) {
    if (off.has(kind)) continue;
    // The pinned schema documents the `account.id` filter, which keeps other accounts' zones out of the answer.
    const todo = kind === "zone" ? "session F's simulator does not accept the account.id filter yet" : false;
    await t.test(kind, { todo }, async () => {
      const refs: string[] = [];
      let cursor: string | null = null;
      do {
        const result: Result = await run("cf_list", { kind, ...(zoneKinds.has(kind) ? { parentRef: "zone-a" } : {}), page: { limit: 2, ...(cursor ? { cursor } : {}) } });
        assert.equal(result.status, "ok", JSON.stringify(result));
        const answer = result as Answer<"cf_list">;
        refs.push(...answer.data!.resources.map((r) => r.ref));
        cursor = answer.coverage.nextCursor;
      } while (cursor);
      assert.deepEqual(refs.sort(), resources.filter((r) => r.kind === kind).map((r) => r.ref).sort());
    });
  }
});

test("bindings from the simulator hide the secret", { skip: simulator }, async () => {
  const { run } = await simulated("healthy");
  const result = (await run("cf_inspect", { ref: "ref-a", view: "bindings" })) as Answer<"cf_inspect">;
  assert.deepEqual(result.data?.edges, [{ from: "ref-a", to: "queue-a", relation: "produces_to" }]);
  assert.ok(!JSON.stringify(result).includes("canary"));
});

test("the simulator's faults end in the right way", { skip: simulator }, async (t) => {
  for (const [scenario, accepted] of [
    ["rate_limited", ["ok"]], ["server_error", ["ok"]], ["connection_reset", ["ok"]], ["malformed", ["ok"]], ["throttling_storm", ["rate_limited"]],
    ["wrong_type", ["provider_schema_changed"]], ["missing_result", ["provider_schema_changed"]], ["token_expired", ["provider_unauthenticated"]],
    ["low_quota", ["ok"]],
  ] as const) {
    await t.test(scenario, async () => {
      const { run, provider } = await simulated(scenario);
      const result = await run("cf_list", { kind: "worker", page: { limit: 10 } });
      const outcome = result.status === "error" ? result.error.reason : result.status;
      assert.ok((accepted as readonly string[]).includes(outcome), `${outcome} after ${provider.calls.length} requests`);
      assert.ok(provider.calls.length <= 3);
      assert.deepEqual(provider.effects, []);
    });
  }
});
