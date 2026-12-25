/**
 * Checks against the other sessions' independent work. Each one is skipped, and says so, while that work is not in this
 * tree. The simulator was written by session F from the same issues, so it checks our requests with a second reading.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { buildReleasePlan, canonicalKind, createConnector, digest, KINDS, OPERATIONS, releasePlanOf, resourceKeyOf, servingDigest, versionRefOf } from "../../index.ts";
import type { Answer, Json, Kind, ResourceBinding, Result, TransportPort } from "../../index.ts";
import { common, demoContext, demoPorts, DemoPolicy, ManualClock, MemoryJournal, MemoryPlans } from "../../testing.ts";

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
  return { provider, resources, transport, run: (tool: string, input: object): Promise<Result> => connector.invoke(context, { tool, input: { ...common({ deadlineMs: 30_000 }), ...input } }, ports) };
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

test("session B's policy names and identifies resources as the shared contract does", { skip: without("identity/profile.ts") }, async () => {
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
  const { steps: _steps, base_version: _base, ...fields } = release();
  const first = { ...fields, contract: "gefi.cloudflare.plan.v1" };
  assert.deepEqual(parsePlan(first), first);
  assert.equal(releasePlanOf(first), null, "both readers take the same document");
  assert.throws(() => parsePlan(release()), "a policy that has not learned the steps refuses them");
});

test("session D's release names versions and states as the shared contract does", { skip: without("release/connector.ts") }, async () => {
  const theirs = await load("release/connector.ts");
  const worker = { accountId: "a".repeat(32), nativeId: "worker-a" };
  const version = versionRefOf(worker, "v");
  assert.equal(theirs["versionRef"](worker, "v"), version);
  assert.equal(theirs["servingDigest"]("worker-a", [{ version, percent: 100 }]), servingDigest("worker-a", [{ version, percent: 100 }]));
});

const upstream = simulator || (/bindings_inherit/.test(readFileSync(new URL("simulator/provider.ts", root), "utf8")) ? false : "unavailable: the simulator in this tree refuses bindings_inherit");
test("the release steps change session F's simulator as approved", { skip: upstream }, async (t) => {
  for (const [health, percents, expected] of [["healthy", [100], "released"], ["healthy", [25, 100], "released"], ["unhealthy", [25, 100], "rolled_back"]] as const) {
    await t.test(`${health} at ${percents.join(" and ")} percent`, async () => {
      const { provider, resources, transport } = await simulated("healthy");
      const target = resources.find((r) => r.kind === "worker")!;
      const live = () => provider.world.collections.get("deployments").filter((r: any) => r.account === target.accountId && r.parent === target.nativeId).at(-1).body.versions;
      const [{ version_id: old }] = live();
      const upload: Json = { metadata: { main_module: "index.js", compatibility_date: "2026-01-01", bindings: [] }, files: [{ name: "index.js", type: "application/javascript+module", base64: "YQ==" }] };
      const plan = buildReleasePlan({
        project: "demo-gefi", profileDigest: digest("profile"), target, baseVersion: versionRefOf(target, old), artifactDigest: digest("bundle"), upload, percents, check: "check-a",
        compatibilityDigest: digest("proof"), maxCostMicrousd: 0, createdAt: "2026-01-01T00:00:00Z", expiresAt: "2026-01-01T01:00:00Z",
      });
      const plans = new MemoryPlans();
      plans.plans.set(digest(plan), plan);
      const journal = new MemoryJournal();
      const ports = demoPorts(transport, {
        plans, journal, policy: new DemoPolicy({ approve: "D" }), health: { verify: async () => health },
        handlers: { cf_deploy: async (_, { release }) => {
          for (let step = release!.next; step !== null; step = release!.next) await release!.run(step, step === "upload" ? upload : undefined);
          return { data: { jobRef: "job-1", targetVersion: "version-1", verificationRef: null } };
        } },
      });
      const connector = createConnector({ clock: new ManualClock(20_000), enabledOperations: ["workers.versions.create", "workers.deployments.create"] });
      const result = await connector.invoke(demoContext({ resources, capabilities: ["R", "D"] }), {
        tool: "cf_deploy", input: { ...common(), planDigest: digest(plan), bundleDigest: digest("bundle"), approvalRef: "approval-1", idempotencyKey: "key-0123456789abcdef" },
      }, ports);
      assert.equal(result.status, expected === "released" ? "ok" : "partial", JSON.stringify(result));
      assert.equal(journal.records.at(-1)?.release?.outcome, expected);
      assert.deepEqual(live().map((each: any) => [each.version_id === old, each.percentage]), [[expected === "rolled_back", 100]]);
      assert.equal(provider.effects.length, expected === "released" ? 1 + percents.length : 3);
    });
  }
});

function release() {
  const target = { ref: `ref_${"c".repeat(40)}`, kind: "worker" as const, accountId: "a".repeat(32), zoneId: null, nativeId: "worker-a" };
  return buildReleasePlan({
    project: "demo-gefi", profileDigest: digest("profile"), target, baseVersion: versionRefOf(target, "v"), artifactDigest: digest("bundle"), upload: { metadata: {} },
    percents: [100], check: "check-a", compatibilityDigest: null, maxCostMicrousd: 0, createdAt: "2026-01-01T00:00:00Z", expiresAt: "2026-01-01T01:00:00Z",
  });
}
