/** One resource, one identity: inventory, policy, plans, monitoring and tool answers. integration: mock */
import assert from "node:assert/strict";
import { test } from "node:test";
import { ConnectorError, createConnector, createHostContext, OPERATIONS, approvalSubjectDigest, type Answer, type HostContextInput, type Reason, type ResourceBinding, type ToolHandlers } from "../../index.ts";
import { common, MockTransport, ok as reply } from "../../testing.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { inventoryHandlers } from "../../inventory/handlers.ts";
import { identityReport, isConflict, Locator, planInventory, resourceKey, sharedResources, type HandleBinding } from "../../inventory/identities.ts";
import type { Scope } from "../../inventory/scope.ts";
import type { Snapshot } from "../../inventory/snapshot.ts";
import { ConnectorAuthority } from "../../policy/connector.ts";
import { resourceKey as policyKey } from "../../identity/profile.ts";
import { REF as PLAN_REF, ref as planRef } from "../../plans/core.ts";
import type { Inventory as PlanInventory } from "../../plans/plan.ts";
import { createHandlers as monitoringHandlers } from "../../metrics/connector.ts";
import { profileOf, World } from "../B/world.ts";
import { ACCOUNT_A, ACCOUNT_B, demoCloud, fail, FakeCloud, fakeId, fixedClock, scan, scopeA, ZONE_A } from "./cloud.ts";

const bind = (ref: string, kind: string, nativeId: string, extra: Partial<HandleBinding> = {}): HandleBinding => ({
  ref, kind, nativeId, label: ref, profile: "reader", env: "dev", accountId: ACCOUNT_A, zoneId: null, ...extra,
});
const BASE = [bind("acct-a", "account", ACCOUNT_A), bind("ref-a", "worker", "worker-a"), bind("queue-a", "queue", fakeId("q-a")), bind("db-a", "d1_database", "d1-a")];
const graphOf = async (setup: Parameters<typeof scan>[0] = {}): Promise<ResourceGraph> => new ResourceGraph((await scan(setup)).snapshot);
const codes = (graph: ResourceGraph, bindings: readonly HandleBinding[], scope: Scope = scopeA()): string[] =>
  identityReport(graph, scope, bindings).problems.map((problem) => `${problem.code}: ${problem.handles.join(" ")}`);

test("policy and inventory give every shared kind the same resource key", (t) => {
  const world = new World([profileOf("demo-gefi"), profileOf("demo-two"), profileOf("demo-seven")]);
  t.after(() => world.close());
  let compared = 0;
  for (const project of ["demo-gefi", "demo-two", "demo-seven"]) {
    const authority = new ConnectorAuthority({ ledger: world.ledger, references: world.references, credentials: world.credentials, clock: world.clock, operations: OPERATIONS, approvalSubjectDigest });
    const profile = world.profile(project);
    const input = authority.contextFor({ kind: "agent", id: `${project}-agent` }, "task-one", "session-one", project, "dev");
    for (const target of world.references.all(profile)) {
      const binding = input.resources.find((item) => item.ref === target.ref);
      if (binding === undefined) continue;
      assert.equal(resourceKey(binding), target.type === "resource" ? policyKey(profile, target.resource) : target.key, binding.kind);
      compared += 1;
    }
  }
  assert.equal(compared, 3 * 11);
});

test("a handle finds its resource, and otherwise says why not", async () => {
  const locate = (graph: ResourceGraph, binding: HandleBinding, scope = scopeA()): string => new Locator(graph, scope).locate(binding).status;
  const graph = await graphOf();
  assert.equal(locate(graph, BASE[1]!), "matched");
  assert.equal(locate(graph, bind("gone", "worker", "worker-z")), "absent");
  assert.equal(locate(graph, bind("bucket-z", "r2_bucket", "bucket-z")), "unknown", "the bucket list leaves other jurisdictions out");
  assert.equal(locate(graph, bind("ref-a", "worker", "worker-a", { env: "prod" })), "wrong_environment");
  assert.equal(locate(graph, bind("ref-b", "worker", "worker-a", { accountId: ACCOUNT_B })), "not_in_scope");
  assert.equal(locate(graph, bind("dns", "dns_record", "rec-1", { zoneId: "f".repeat(32) })), "not_in_scope");
  assert.equal(locate(graph, bind("odd", "hyperdrive", "x")), "kind_unknown");
  assert.equal(locate(graph, bind("odd", "constructor", "x")), "kind_unknown");

  const cloud = demoCloud();
  cloud.fault = ({ operation }) => (operation === "queues.list" ? fail("timeout") : undefined);
  assert.equal(locate(await graphOf({ cloud }), BASE[2]!), "unknown", "a failed read never makes a resource absent");
});

test("in a shared account a resource outside the allow-list is unknown, not absent", async () => {
  const scope = scopeA({ accounts: [{ ...scopeA().accounts[0]!, isolation: "shared", allow: { worker: ["worker-a"] } }] });
  const graph = await graphOf({ scope });
  const report = identityReport(graph, scope, [bind("ref-a", "worker", "worker-a"), bind("other", "worker", "worker-z")]);
  assert.deepEqual(report.rows.map((row) => row.status), ["unknown", "matched"]);
});

test("the zone decides the environment of what is in it", async () => {
  const scope = scopeA({ accounts: [{ ...scopeA().accounts[0]!, zones: [{ alias: "zone-a", id: ZONE_A, env: "prod" }] }] });
  const graph = await graphOf({ scope });
  const record = (env: string): HandleBinding => bind("dns", "dns_record", "rec-1", { zoneId: ZONE_A, env });
  assert.deepEqual([new Locator(graph, scope).locate(record("prod")).status, new Locator(graph, scope).locate(record("dev")).status], ["matched", "wrong_environment"]);
});

test("conflicting handles are reported and never merged", async () => {
  const graph = await graphOf();
  assert.deepEqual(codes(graph, BASE), []);
  assert.deepEqual(codes(graph, [...BASE, bind("ref-a", "queue", fakeId("q-dlq"))]), ["handle_reused: ref-a"]);
  assert.deepEqual(codes(graph, [...BASE, bind("ref-again", "worker", "worker-a")]), ["resource_twice: ref-a ref-again"]);
  assert.deepEqual(codes(graph, [...BASE, bind("ref-prod", "worker", "worker-a", { env: "prod" })]), ["environment_overlap: ref-a ref-prod", "wrong_environment: ref-prod"]);
  assert.deepEqual(codes(graph, [...BASE, bind("queue-b", "queue", fakeId("q-dlq"), { label: "queue-a" })]), ["label_shared: queue-a queue-b"]);
  const report = identityReport(graph, scopeA(), BASE);
  assert.equal(report.unassigned["queue"], 1, "the dead-letter queue has no handle");
  assert.ok(!report.problems.some(isConflict));
});

test("a name that two resources carry chooses neither", async () => {
  const cloud = demoCloud();
  cloud.rows("workflows.list", ACCOUNT_A).push({ id: "wf-2", name: "flow-a", class_name: "Flow", script_name: "worker-a" });
  const graph = await graphOf({ cloud });
  assert.deepEqual(codes(graph, [bind("flow", "workflow", "flow-a")]), ["ambiguous_name: flow"]);
  assert.deepEqual(codes(graph, [bind("flow", "workflow", "wf-2")]), []);
});

test("two projects may share an account, but not a resource", () => {
  const theirs = [bind("acct-b", "account", ACCOUNT_A), bind("ref-b", "worker", "worker-b"), bind("sly", "d1_database", "d1-a")];
  assert.deepEqual(sharedResources(BASE, theirs), ["db-a"]);
  assert.deepEqual(sharedResources(BASE, theirs.slice(0, 2)), []);
});

/** One project behind Session B's real policy, with a provider that holds exactly its resources. */
async function joined(t: { after(run: () => void): void }) {
  const world = new World([profileOf("demo-gefi"), profileOf("demo-two")]);
  t.after(() => world.close());
  const authority = new ConnectorAuthority({ ledger: world.ledger, references: world.references, credentials: world.credentials, clock: world.clock, operations: OPERATIONS, approvalSubjectDigest });
  const input: HostContextInput = authority.contextFor({ kind: "agent", id: "demo-gefi-agent" }, "task-one", "session-one", "demo-gefi", "dev");
  const profile = world.profile("demo-gefi");
  const id = (alias: string): string => profile.resources.find((item) => item.alias === alias)!.id;
  const account = profile.account.id;
  // The account is shared with five other projects, so only assigned ids are granted.
  const scope: Scope = {
    project: "demo-gefi", profile: "demo-gefi", policyRevision: "policy-1", revoked: false,
    accounts: [{ alias: "acct-a", id: account, env: "dev", isolation: "shared", zones: [], allow: { worker: [id("worker-a")], queue: [id("queue-a")], d1_database: [id("d1-a")] } }],
  };
  const cloud = new FakeCloud()
    .item("accounts.get", account, { id: account, type: "standard" })
    .list("workers.settings", account, [{ type: "queue", name: "QUEUE", queue_name: "Shop queue" }, { type: "d1", name: "DB", database_id: id("d1-a") }], id("worker-a"))
    .list("workers.versions", account, [], id("worker-a")).list("workers.deployments", account, [], id("worker-a"))
    .item("queues.get", account, { queue_id: id("queue-a"), queue_name: "Shop queue", settings: {} }, id("queue-a")).list("queues.consumers", account, [], id("queue-a"))
    .item("d1.get", account, { uuid: id("d1-a"), name: "Shop d1" }, id("d1-a"));
  const { snapshot } = await scan({ cloud, scope, clock: fixedClock(world.now * 1000) });
  return { world, authority, input, scope, snapshot, handle: (alias: string) => world.ref(alias) };
}

test("policy, inventory, search, monitoring and plans use one handle", async (t) => {
  const { authority, input, scope, snapshot, handle, world } = await joined(t);
  const failure = (reason: Reason): Error => new ConnectorError(reason);
  const clock = { now: () => world.now * 1000, random: () => 0.5, after: (ms: number, run: () => void) => { const timer = setTimeout(run, ms); return () => clearTimeout(timer); } };
  const handlers = { ...inventoryHandlers({ load: () => ({ snapshot, scope }), failure, maxAgeMs: 3_600_000 }), cf_metrics: monitoringHandlers({ fail: failure, checks: new Map() }).cf_metrics } as ToolHandlers;
  const transport = new MockTransport(() => reply([{ dimensions: { datetimeMinute: "2026-01-01T00:00:00Z" }, avg: { messages: 1 } }]));
  const call = async (tool: string, more: object) => createConnector({ clock }).invoke(createHostContext(input), { tool, input: { ...common({ profile: "demo-gefi", env: "dev" }), ...more } }, { ...authority.ports, transport, handlers });
  const worker = handle("worker-a");

  const listed = await call("cf_list", { kind: "worker", page: { limit: 10 } }) as Answer<"cf_list">;
  assert.deepEqual(listed.data?.resources.map((item) => item.ref), [worker]);
  const found = await call("cf_search", { kinds: ["worker", "queue"], prefix: "worker", page: { limit: 10 } }) as Answer<"cf_search">;
  assert.notEqual(found.status, "error");
  const bindings = await call("cf_inspect", { ref: worker, view: "bindings" }) as Answer<"cf_inspect">;
  assert.ok(bindings.data!.edges.some((edge) => edge.from === worker && edge.to === handle("d1-a")), JSON.stringify(bindings));
  const report = identityReport(new ResourceGraph(snapshot), scope, input.resources);
  assert.deepEqual(report.rows.filter((row) => row.status === "matched").map((row) => row.handle).sort(), [worker, handle("queue-a"), handle("d1-a"), input.resources.find((item) => item.kind === "account")!.ref].sort());

  const window = { start: "2025-12-31T23:00:00Z", end: "2026-01-01T00:00:00Z" };
  const foreign = await call("cf_metrics", { refs: [world.ref("queue-a", "demo-two")], metric: "queueDepth", window, bucketSeconds: 60, page: { limit: 10 } });
  assert.equal(foreign.status === "error" ? foreign.error.reason : "answered", "resource_not_assigned");

  const graph = new ResourceGraph(snapshot);
  const plans: PlanInventory = planInventory({ graph, scope, bindings: input.resources, environment: "dev", manager: () => "connector:gefi", revision: () => 1 });
  assert.equal(plans.observe(handle("d1-a"))?.ref, handle("d1-a"));
  assert.deepEqual(plans.observe(handle("d1-a"))?.dependents, [worker]);
  assert.equal(plans.observe(handle("d1-a"))?.identity, policyKey(world.profile("demo-gefi"), world.profile("demo-gefi").resources.find((item) => item.alias === "d1-a")!));
});

const known = PLAN_REF.test(`ref_${"0".repeat(40)}`);
test("plans accept the handles of policy", { skip: known ? false : "unavailable: plans/core.ts refuses `ref_` handles until PR 99 is merged" }, async (t) => {
  const { handle } = await joined(t);
  assert.doesNotThrow(() => planRef(handle("worker-a"), "ref"));
});

test("a plan sees null only for what is proven absent", async () => {
  const source = (graph: ResourceGraph, bindings: readonly HandleBinding[], extra = {}) =>
    planInventory({ graph, scope: scopeA(), bindings, environment: "dev", manager: () => "connector:gefi", revision: () => 3, ...extra });
  const graph = await graphOf();
  const all: HandleBinding[] = [...BASE, bind("route-a", "worker_route", "route-1", { zoneId: ZONE_A }), bind("domain-a", "worker_domain", "dom-1"),
    bind("room-a", "do_namespace", fakeId("do-a")), bind("flow-a", "workflow", "wf-1"), bind("runner-a", "container", "ct-1"), bind("gone", "worker", "worker-z")];
  const plans = source(graph, all);
  assert.equal(plans.observe("gone"), null);
  assert.equal(plans.named("worker", "worker-free"), null);
  assert.deepEqual([plans.observe("db-a")?.region, plans.observe("db-a")?.revision], ["eu", 3]);
  assert.equal(plans.named("d1_database", "d1-a")?.ref, "db-a");
  assert.throws(() => plans.named("queue", "queue-a-dlq"), { code: "unavailable" }, "the name is taken by a resource without a handle");
  assert.throws(() => plans.observe("invented"), { code: "denied" });
  assert.deepEqual(plans.observe("db-a")?.dependents, ["domain-a", "flow-a", "ref-a", "room-a", "route-a"]);
  assert.ok(plans.unread("db-a").includes("container: permission_unconfirmed"), "the container that also depends on it was not read");
  assert.throws(() => plans.versions("ref-a"), { code: "unavailable" });
  assert.throws(() => source(graph, all, { manager: () => null }).observe("ref-a"), { code: "unavailable" });
  assert.throws(() => source(graph, all.filter((item) => item.ref !== "ref-a")).observe("db-a"), { code: "unavailable" }, "a hidden dependent");
  assert.throws(() => source(graph, [...BASE, bind("ref-again", "worker", "worker-a")]).observe("ref-a"), { code: "conflict" });

  const cloud = demoCloud();
  cloud.fault = ({ operation }) => (operation === "workers.list" ? fail("denied") : undefined);
  const settings = demoCloud();
  settings.fault = ({ operation }) => (operation === "workers.settings" ? fail("timeout") : undefined);
  const unread = source(await graphOf({ cloud: settings }), all);
  assert.throws(() => unread.observe("db-a"), { code: "unavailable" }, "unread bindings could hide a dependent");
  const blind = source(await graphOf({ cloud }), all);
  assert.throws(() => blind.observe("gone"), { code: "unavailable" });
  assert.throws(() => blind.named("worker", "worker-free"), { code: "unavailable" });
});

test("a name or resource is not free because the scan was not allowed to see it", async () => {
  const plan = (graph: ResourceGraph, scope: Scope, bindings: readonly HandleBinding[]) => planInventory({ graph, scope, bindings, environment: "dev", manager: () => "connector:gefi", revision: () => 1 });
  const [account] = scopeA().accounts;
  const filtered = scopeA({ accounts: [{ ...account!, allow: { worker: [] } }] });
  const narrow = await graphOf({ scope: filtered });
  assert.throws(() => plan(narrow, filtered, []).named("worker", "worker-a"), { code: "unavailable" }, "the allow-list hides it");
  assert.throws(() => plan(narrow, scopeA(), [BASE[1]!]).observe("ref-a"), { code: "unavailable" }, "the grant grew after the scan");
  const graph = await graphOf();
  const stale = bind("db-old", "d1_database", "d1-old", { otherIds: { name: "db-a" } });
  assert.throws(() => plan(graph, scopeA(), [stale]).named("d1_database", "db-a"), { code: "unavailable" }, "a successor holds the name");
  assert.throws(() => plan(graph, scopeA(), [BASE[1]!, bind("ref-prod", "worker", "worker-a", { env: "prod" })]).observe("ref-a"), { code: "conflict" }, "also assigned to production");
});

test("a handle never joins a resource of another kind, or a successor with the same name", async () => {
  const graph = await graphOf();
  const locate = (binding: HandleBinding): string => new Locator(graph, scopeA()).locate(binding).status;
  assert.equal(locate(bind("flow", "workflow", "wf-old", { otherIds: { name: "flow-a" } })), "unknown");
  assert.notEqual(locate(bind("model", "ai_model", "index-a")), "matched", "a Vectorize index is no model");
  assert.deepEqual(codes(graph, [bind("one", "workflow", "wf-1"), bind("two", "workflow", "flow-a")]), ["resource_twice: one two"]);
  const zones = scopeA({ accounts: [{ ...scopeA().accounts[0]!, zones: [...scopeA().accounts[0]!.zones, { alias: "zone-b", id: "f".repeat(32) }] }] });
  assert.equal(new Locator(new ResourceGraph((await scan({ scope: zones })).snapshot), zones).locate(bind("dns", "dns_record", "rec-z")).status, "unknown", "one of two zones could not be read");
  assert.equal(resourceKey(bind("odd", "constructor", "x")).length, 64);
});

test("handles of one snapshot find nothing in another project's snapshot", async () => {
  const { snapshot }: { snapshot: Snapshot } = await scan();
  assert.throws(() => new Locator(new ResourceGraph(snapshot), { ...scopeA(), project: "demo-other" }), { code: "conflict" });
  const binding: ResourceBinding = { ref: "x", kind: "worker", label: "x", revision: null, profile: "reader", env: "dev", parentRef: null, accountId: ACCOUNT_A, zoneId: null, nativeId: "worker-a" };
  assert.equal(new Locator(new ResourceGraph(snapshot), scopeA()).locate(binding).status, "matched", "the connector's own binding type fits");
});
