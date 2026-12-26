/** The three catalogue tools of #59, answered from a snapshot through one caller's handles. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { INSPECT } from "../../registry/tuples.ts";
import { inventoryHandlers, type InspectView, type CallScope, type HandleBinding, type HandlerOptions } from "../../inventory/handlers.ts";
import type { Scope } from "../../inventory/scope.ts";
import type { Snapshot } from "../../inventory/snapshot.ts";
import { ACCOUNT_A, ACCOUNT_B, CANARY, EPOCH, ZONE_A, demoCloud, fail, fakeId, fullApprovals, scan, scopeA, scopeB } from "./cloud.ts";

const bind = (ref: string, kind: string, nativeId: string, extra: Partial<HandleBinding> = {}): HandleBinding => ({
  ref, kind, nativeId, label: ref, profile: "reader", env: "dev", accountId: ACCOUNT_A, zoneId: null, ...extra,
});
const zoned = { zoneId: ZONE_A };
const HANDLES: readonly HandleBinding[] = [
  bind("acct-a", "account", ACCOUNT_A), bind("zone-a", "zone", ZONE_A, zoned), bind("ref-a", "worker", "worker-a"), bind("queue-a", "queue", fakeId("q-a")),
  bind("db-a", "d1_database", "d1-a"), bind("bucket-a", "r2_bucket", "bucket-a"), bind("kv-a", "kv_namespace", fakeId("kv-a")), bind("site-a", "pages_project", "site-a"),
  bind("room-a", "do_namespace", fakeId("do-a")), bind("index-a", "vectorize_index", "index-a"), bind("model-a", "ai_model", "@cf/demo/model"), bind("gateway-a", "ai_gateway", "gw-a"),
  bind("flow-a", "workflow", "flow-a"), bind("runner-a", "container", "ct-1"), bind("route-a", "worker_route", "route-1", zoned), bind("domain-a", "worker_domain", "dom-1"),
  bind("dns-a", "dns_record", "rec-1", zoned), bind("waf-a", "zone_ruleset", "rs-zone", zoned), bind("root-a", "account_ruleset", "rs-root"), bind("app-a", "access_app", "app-1"),
  bind("staff-a", "access_policy", "ap-1"), bind("rule-a", "gateway_rule", "gwr-1"), bind("op-a", "api_operation", "op-1", zoned), bind("name-a", "registration", "demo.example"),
];

function callScope(targets: readonly string[] = [], resources = HANDLES, now = EPOCH): CallScope {
  return {
    context: { project: "demo-gefi", resources },
    targets: targets.map((ref) => resources.find((item) => item.ref === ref)!),
    clock: { now: () => now },
    slice: (items, page, revision) => {
      const [at = "0", mark = revision] = (page.cursor ?? "").split("_").filter((part) => part !== "");
      assert.equal(mark, revision);
      const end = Number(at) + page.limit;
      return { items: items.slice(Number(at), end), coverage: { complete: end >= items.length, gaps: [], nextCursor: end < items.length ? `${end}_${revision}` : null } };
    },
  };
}
class Failure extends Error {}
const handlersFor = (snapshot: Snapshot, scope: Scope, extra: Partial<HandlerOptions> = {}): ReturnType<typeof inventoryHandlers> =>
  inventoryHandlers({ load: () => ({ snapshot, scope }), failure: (reason) => new Failure(reason), maxAgeMs: 3_600_000, ...extra });
const common = { profile: "reader", env: "dev" };
const page = { limit: 100 };
const scope = scopeA({ approvals: fullApprovals });

test("every assigned kind is listed by its handle, with no provider id in the answer", async () => {
  const cloud = demoCloud();
  const handlers = handlersFor((await scan({ scope, cloud })).snapshot, scope);
  const calls = cloud.calls.length;
  for (const { ref, kind, zoneId } of HANDLES) {
    const targets = zoneId !== null && kind !== "zone" ? ["zone-a"] : [];
    const answer = await handlers.cf_list({ ...common, kind: kind as "worker", page }, callScope(targets));
    assert.deepEqual(answer.data.resources.map((item) => item.ref), [ref], kind);
    assert.match(answer.data.resources[0]?.revision ?? "", /^[0-9a-f]{64}$/u);
    for (const secret of [CANARY, ACCOUNT_A, ZONE_A, fakeId("q-a")]) assert.ok(!JSON.stringify(answer).includes(secret));
  }
  assert.equal(cloud.calls.length, calls, "a stored snapshot needs no provider call");
});

test("a binding view links the Worker to assigned resources and flags the others", async () => {
  const handlers = handlersFor((await scan({ scope })).snapshot, scope);
  const answer = await handlers.cf_inspect({ ...common, view: "bindings" }, callScope(["ref-a"]));
  assert.deepEqual(answer.data.edges.map((edge) => `${edge.from} ${edge.relation} ${edge.to}`).sort(), ["bucket-a", "db-a", "flow-a", "index-a", "kv-a", "queue-a", "room-a"].map((to) => `ref-a uses ${to}`));
  assert.equal(answer.data.items.length, 10);
  assert.ok(!JSON.stringify(answer).includes(CANARY));
  const fewer = await handlers.cf_inspect({ ...common, view: "bindings" }, callScope(["ref-a"], HANDLES.filter((item) => item.ref !== "db-a")));
  assert.ok(fewer.coverage.gaps.includes("target_not_assigned") && !fewer.coverage.complete);
  assert.ok(!JSON.stringify(fewer).includes("db-a"));
});

test("each view answers or names its gap", async () => {
  const handlers = handlersFor((await scan({ scope })).snapshot, scope);
  const inspect = (ref: string, view: "summary") => handlers.cf_inspect({ ...common, view, page }, callScope([ref]));
  assert.deepEqual((await inspect("ref-a", "routes" as "summary")).data.items.map((item) => item.label), ["domain-a", "route-a"]);
  assert.deepEqual((await inspect("ref-a", "versions" as "summary")).data.items.map((item) => item.label), ["v1", "v2"]);
  assert.equal((await inspect("ref-a", "deployments" as "summary")).data.items.length, 2);
  assert.equal((await inspect("queue-a", "config" as "summary")).data.items.length, 1);
  const migrations = await inspect("db-a", "migrations" as "summary");
  assert.equal(migrations.data.fields.find((field) => field.name === "migration_status")?.value, "unknown");
  assert.ok((await inspect("bucket-a", "objects" as "summary")).data.fields.some((field) => field.name === "objects_seen" && field.value === 2));
});

test("search finds a literal prefix among the caller's handles only", async () => {
  const handlers = handlersFor((await scan({ scope })).snapshot, scope);
  const search = async (prefix: string, resources = HANDLES): Promise<string[]> => (await handlers.cf_search({ ...common, kinds: ["worker", "queue", "worker_route"], prefix, page }, callScope([], resources))).data.matches.map((item) => `${item.ref}.${item.field}`);
  assert.deepEqual(await search("QUEUE"), ["queue-a.label"]);
  assert.deepEqual(await search("api.demo"), ["route-a.pattern"]);
  assert.deepEqual(await search(".*"), []);
  assert.deepEqual(await search("queue", HANDLES.filter((item) => item.ref !== "queue-a")), []);
});

test("paging returns every handle once", async () => {
  const handlers = handlersFor((await scan({ scope })).snapshot, scope);
  const seen: string[] = [];
  let cursor: string | undefined;
  do {
    const answer = await handlers.cf_search({ ...common, kinds: ["worker", "queue", "d1_database", "r2_bucket", "kv_namespace"], prefix: "", page: { limit: 2, cursor } }, callScope());
    seen.push(...answer.data.matches.map((item) => item.ref));
    cursor = answer.coverage.nextCursor ?? undefined;
  } while (cursor !== undefined);
  assert.deepEqual(seen, ["bucket-a", "db-a", "kv-a", "queue-a", "ref-a"]);
});

test("an assigned bucket that the list does not show is not called gone", async () => {
  const handlers = handlersFor((await scan({ scope })).snapshot, scope);
  const list = async (resources = HANDLES) => (await handlers.cf_list({ ...common, kind: "r2_bucket", page }, callScope([], resources))).coverage;
  assert.deepEqual([(await list()).complete, (await list()).gaps], [true, []]);
  const other = await list([...HANDLES, bind("bucket-eu", "r2_bucket", "bucket-eu")]);
  assert.deepEqual([other.complete, other.gaps], [false, ["assigned_resource_not_seen", "default_jurisdiction_only"]]);
  const search = await handlers.cf_search({ ...common, kinds: ["r2_bucket"], prefix: "", page }, callScope([], [...HANDLES, bind("bucket-eu", "r2_bucket", "bucket-eu")]));
  assert.deepEqual(search.coverage.gaps, ["default_jurisdiction_only"]);
});

test("a failed read and an old snapshot make the answer partial", async () => {
  const cloud = demoCloud();
  cloud.fault = ({ operation }) => (operation === "queues.list" ? fail("denied") : undefined);
  const { snapshot } = await scan({ scope, cloud });
  const denied = await handlersFor(snapshot, scope).cf_list({ ...common, kind: "queue", page }, callScope());
  assert.deepEqual([denied.data.resources, denied.coverage.complete], [[], false]);
  assert.ok(denied.coverage.gaps.includes("scan_denied") && denied.coverage.gaps.includes("assigned_resource_not_seen"));
  const old = await handlersFor(snapshot, scope).cf_list({ ...common, kind: "worker", page }, callScope([], HANDLES, EPOCH + 7_200_000));
  assert.deepEqual(old.coverage.gaps, ["snapshot_stale"]);
});

test("another project's snapshot, account or profile gives nothing", async () => {
  const foreign = (await scan({ scope: scopeB })).snapshot;
  await assert.rejects(handlersFor(foreign, scopeB).cf_list({ ...common, kind: "worker", page }, callScope()), Failure);
  await assert.rejects(handlersFor(foreign, scope, { load: () => null }).cf_list({ ...common, kind: "worker", page }, callScope()), Failure);
  const handlers = handlersFor((await scan({ scope })).snapshot, scope);
  const stolen = bind("stolen", "worker", "worker-a", { accountId: ACCOUNT_B });
  assert.deepEqual((await handlers.cf_list({ ...common, kind: "worker", page }, callScope([], [HANDLES[0]!, stolen]))).data.resources, []);
  assert.deepEqual((await handlers.cf_search({ ...common, profile: "writer", kinds: ["worker"], prefix: "ref", page }, callScope())).data.matches, []);
  await assert.rejects(handlers.cf_list({ ...common, kind: "dns_record", page }, callScope()), Failure);
});

test("every kind and view that the connector offers gives data or names its gap", async () => {
  const handlers = handlersFor((await scan({ scope })).snapshot, scope);
  const empty: string[] = [];
  for (const [kind, views] of Object.entries(INSPECT)) {
    const handle = HANDLES.find((item) => item.kind === kind);
    assert.ok(handle !== undefined, kind);
    for (const view of Object.keys(views)) {
      const { data, coverage } = await handlers.cf_inspect({ ...common, view: view as InspectView, page }, callScope([handle.ref]));
      if (data.fields.length + data.items.length > 0) continue;
      empty.push(`${kind}.${view}`);
      assert.ok(coverage.gaps.length > 0, `${kind}.${view} is empty and does not say why`);
    }
  }
  assert.deepEqual(empty, []);
});

test("versions show their share of traffic and whether a build is linked", async () => {
  const handlers = handlersFor((await scan({ scope })).snapshot, scope);
  const { data } = await handlers.cf_inspect({ ...common, view: "versions", page }, callScope(["ref-a"]));
  const of = (label: string, name: string): unknown => data.items.find((item) => item.label === label)?.fields.find((field) => field.name === name)?.value;
  assert.deepEqual([of("v2", "active_percentage"), of("v2", "build_linked"), of("v2", "build_branch")], [90, true, "main"]);
  assert.deepEqual([of("v1", "active_percentage"), of("v1", "build_linked"), of("v1", "build_branch")], [10, false, null]);
});
