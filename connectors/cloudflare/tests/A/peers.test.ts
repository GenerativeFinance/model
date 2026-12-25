/**
 * Checks against the other sessions' independent work. Each one is skipped, and says so, while that work is not in this
 * tree. The simulator was written by session F from the same issues, so it checks our requests with a second reading.
 */
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { test } from "node:test";
import { bodyDigestOf, canonicalKind, createConnector, deploymentBody, digest, KINDS, OPERATIONS, plannedVersion, resourceKeyOf, servingDigest, stepPlanOf, versionRefOf } from "../../index.ts";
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
    await t.test(kind, async () => {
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

test("session B's policy names and identifies resources as the shared contract does", { skip: without("identity/profile.ts") }, async (t) => {
  const [{ resourceKey }, { KINDS: theirs }, { parsePlan }] = await Promise.all([load("identity/profile.ts"), load("policy/operations.ts"), load("policy/documents.ts")]);
  // The policy knows fewer kinds. Each one it knows has exactly one counterpart here.
  assert.deepEqual((theirs as string[]).filter((name) => !canonicalKind(name, KINDS)), []);
  assert.deepEqual([canonicalKind("d1", KINDS), canonicalKind("zone_setting", KINDS)], [{ kind: "d1_database", part: null }, { kind: "zone", part: "zone_setting" }]);
  const target = { accountId: "a".repeat(32), zoneId: null, kind: "d1_database" as const, nativeId: "db" };
  assert.equal(resourceKeyOf(target), resourceKey({ account: { id: target.accountId }, zones: [] }, { kind: "d1", id: "db", zone: null }));
  assert.equal(
    resourceKeyOf({ ...target, kind: "dns_record", zoneId: "b".repeat(32) }),
    resourceKey({ account: { id: target.accountId }, zones: [{ alias: "z", id: "b".repeat(32) }] }, { kind: "dns_record", id: "db", zone: "z" }),
  );
  const fields = {
    project: "demo-gefi", environment: "dev", profile_digest: digest("p"), operation: "deploy", kind: "worker", ref: `ref_${"c".repeat(40)}`, resource_key: digest("r"),
    base_state_digest: digest("s"), desired_state_digest: digest("t"), artifact_digest: digest("a"), max_cost_microusd: 0, created_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-01T01:00:00Z",
  };
  const first = { contract: "gefi.cloudflare.plan.v1", ...fields };
  assert.deepEqual(parsePlan(first), first);
  assert.equal(stepPlanOf(first), null, "both readers take the same document");
  const step = { operation: "workers.versions.create", state_digest: digest("s"), body_digest: digest("b"), traffic: null, max_cost_microusd: 0 };
  const second = {
    ...fields, contract: "gefi.cloudflare.plan.v2", version_ref: null, recovers: null, release: { digest: digest("x"), position: 0, resource_keys: [digest("r")], depends_on: [] },
    steps: [step, { ...step, operation: "workers.deployments.create", traffic: [{ version: "$step:0", percent: 100 }] }],
  };
  assert.deepEqual(stepPlanOf(second), second);
  // The policy in this tree may not know steps yet. If it does, it must read the same document.
  if ("checkSteps" in (existsSync(new URL("policy/state.ts", root)) ? await load("policy/state.ts") : {})) assert.deepEqual(parsePlan(second), second);
  else t.diagnostic("not_run: the policy in this tree has no plans with steps");
});

for (const [session, path] of [["B", "policy/state.ts"], ["D", "release/live.ts"]] as const) {
  test(`session ${session} names versions, states and bodies as the shared contract does`, { skip: without(path) }, async () => {
    const theirs = await load(path);
    const worker = { accountId: "a".repeat(32), nativeId: "worker-a" };
    const version = versionRefOf(worker, "v");
    const serving = [{ version: plannedVersion(0), percent: 10 }, { version, percent: 90 }];
    assert.equal(session === "B" ? theirs["versionRef"](worker.accountId, worker.nativeId, "v") : theirs["versionRef"](worker, "v"), version);
    assert.equal(theirs["servingDigest"]("worker-a", serving), servingDigest("worker-a", serving));
    assert.equal(theirs["bodyDigest"](theirs["deploymentBody"](serving)), bodyDigestOf(deploymentBody(serving)));
  });
}
