/** One test per defect found by the adversarial review of this branch, so that none of them returns. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { compareSnapshots } from "../../inventory/drift.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { affectedBy, dependentsOf, routesReaching, workersDependingOn } from "../../inventory/impact.ts";
import { parseJsonc } from "../../inventory/intent/jsonc.ts";
import { parseToml } from "../../inventory/intent/toml.ts";
import { readDeployWorkflow } from "../../inventory/intent/workflow.ts";
import { readWrangler } from "../../inventory/intent/wrangler.ts";
import { Inventory } from "../../inventory/query.ts";
import type { Scope } from "../../inventory/scope.ts";
import type { Snapshot } from "../../inventory/snapshot.ts";
import { ACCOUNT_A, ACCOUNT_B, allowAll, CANARY, demoCloud, EPOCH, fail, type FakeCloud, find, fixedClock, fullApprovals, type Json, ok, scan, scopeA, ZONE_A } from "./cloud.ts";

const scope = scopeA({ approvals: fullApprovals });
const ZONE_B = "d".repeat(32);
const [ACCOUNT] = scope.accounts as [Scope["accounts"][number]];
const twoZones: Scope = { ...scope, accounts: [{ ...ACCOUNT, zones: [...ACCOUNT.zones, { alias: "zone-b", id: ZONE_B }] }] };
const withZoneB = (cloud: FakeCloud): FakeCloud => cloud.item("zones.get", ZONE_B, { id: ZONE_B, name: "second.example", account: { id: ACCOUNT_A } });
const take = async (cloud = demoCloud(), over: Scope = scope): Promise<Snapshot> => (await scan({ scope: over, cloud })).snapshot;
const inventoryOf = (snapshot: Snapshot): Inventory => new Inventory({ snapshot, profile: "reader", policy: allowAll, clock: fixedClock(EPOCH), maxAgeMs: 1000, cursorKey: Buffer.alloc(32, 1) });
const denied = (operation: string, when: (path: Readonly<Record<string, string>>) => boolean = () => true): FakeCloud => {
  const cloud = demoCloud();
  cloud.fault = (request) => (request.operation === operation && when(request.path) ? fail("denied") : undefined);
  return cloud;
};
const edited = (operation: Parameters<FakeCloud["rows"]>[0], owner: string, change: Json, parent = ""): FakeCloud => {
  const cloud = demoCloud();
  Object.assign(cloud.rows(operation, owner, parent)[0]!, change);
  return cloud;
};

test("one malformed record is never a proven deletion", async () => {
  const base = await take();
  const cases = [["dns.list", ZONE_A, { name: null }], ["dns.list", ZONE_A, { type: 5 }], ["workers.routes", ZONE_A, { pattern: 7 }], ["workers.domains", ACCOUNT_A, { hostname: null }], ["workers.domains", ACCOUNT_A, { zone_id: undefined }]] as const;
  for (const [operation, owner, change] of cases) {
    const drift = compareSnapshots(base, await take(edited(operation, owner, change)));
    assert.deepEqual(drift.removed, [], operation);
    assert.equal(drift.unknown.length, 1, operation);
    assert.equal(drift.conclusive, false);
  }
});

test("a field of the wrong type is unread, not changed", async () => {
  const base = await take();
  const cases = [["d1.list", ACCOUNT_A, { jurisdiction: 5 }], ["workers.routes", ZONE_A, { script: 5 }], ["workers.list", ACCOUNT_A, { handlers: "fetch" }], ["pages.projects", ACCOUNT_A, { build_config: [] }], ["queues.list", ACCOUNT_A, { settings: "x" }]] as const;
  for (const [operation, owner, change] of cases) {
    const drift = compareSnapshots(base, await take(edited(operation, owner, change)));
    assert.deepEqual([drift.changed, drift.removed, drift.edges.filter((edge) => edge.change === "removed" || edge.change === "changed")], [[], [], []], operation);
    assert.equal(drift.conclusive, false, operation);
  }
});

test("a schema or ledger that was not read leaves the migration status open", async () => {
  const migrations = [{ name: "0001", sha256: "a" }];
  const ledger = [{ name: "0001" }];
  const status = async (baseline: object, cloud = demoCloud()): Promise<Snapshot> => (await scan({ scope, cloud, storage: { baselines: { "d1-a": { migrations, ...baseline } } } })).snapshot;
  const diverged = await status({ ledger, schemaDigest: "0" });
  assert.equal(find(diverged, "d1_database").attrs["migration_status"], "diverged");
  const unread = await status({ ledger, schemaDigest: "0" }, denied("d1.schema"));
  assert.equal(find(unread, "d1_database").attrs["migration_status"], "unknown");
  assert.deepEqual(compareSnapshots(diverged, unread).changed, []);
  assert.deepEqual(compareSnapshots(await status({ ledger }), await status({})).changed, []);
});

test("a renamed environment is a change of scope, not a deleted estate", async () => {
  const renamed = { ...scope, accounts: [{ ...ACCOUNT, env: "staging" }] };
  const drift = compareSnapshots(await take(), await take(demoCloud(), renamed));
  assert.deepEqual([drift.removed, drift.added], [[], []]);
  assert.ok(drift.unknown.length > 40 && drift.unknown.filter((item) => item.kind !== "placement").every((item) => item.reason === "scope_changed"));
});

test("what the base could not see is discovered, not added", async () => {
  const drift = compareSnapshots(await take(denied("kv.list")), await take());
  assert.deepEqual([drift.added, drift.discovered.map((item) => item.kind), drift.conclusive], [[], ["kv_namespace"], false]);
  assert.ok(drift.edges.every((edge) => edge.change === "discovered"));
});

test("records outside the grant leave no name and no count", async () => {
  const narrow: Scope = { ...scope, accounts: [{ ...ACCOUNT, allow: { worker: ["worker-a"] } }] };
  const cloud = demoCloud();
  cloud.rows("workers.domains", ACCOUNT_A).push({ id: "dom-3", hostname: "other.demo.example", zone_id: ZONE_A, service: "secret-tenant-worker" });
  const snapshot = await take(cloud, narrow);
  assert.ok(!JSON.stringify(snapshot).includes("secret-tenant-worker"));
  assert.ok(snapshot.unresolved.some((item) => item.edge === "hosts" && item.status === "hidden"));
});

test("one approval does not open the same name in two accounts", async () => {
  const both = (prefixes: Record<string, string[]>): Scope => ({ ...scope, accounts: [ACCOUNT, { alias: "acct-b", id: ACCOUNT_B, env: "dev", isolation: "dedicated", zones: [] }], approvals: { ...fullApprovals, r2Prefixes: prefixes } });
  const cloud = (): FakeCloud => demoCloud().list("r2.list", ACCOUNT_B, [{ name: "bucket-a" }]).list("r2.objects", ACCOUNT_B, [{ key: "reports/x", size: 1 }], "bucket-a");
  const read = async (prefixes: Record<string, string[]>): Promise<string[]> => (await take(cloud(), both(prefixes))).nodes.filter((node) => node.kind === "r2_bucket" && node.facts["objects_seen"] !== undefined).map((node) => node.account);
  assert.deepEqual(await read({ "bucket-a": ["reports/"] }), []);
  assert.deepEqual(await read({ "acct-a/bucket-a": ["reports/"] }), ["acct-a"]);
});

test("a reference never lands in another zone", async () => {
  const managed = { id: "managed", kind: "managed", phase: "http_request_firewall_managed", version: "1" };
  const cloud = withZoneB(demoCloud()).list("rulesets.zone_list", ZONE_B, [managed]);
  cloud.item("rulesets.zone_get", ZONE_A, { id: "rs-zone", version: "3", rules: [{ action: "execute", action_parameters: { id: "managed" } }] }, "rs-zone");
  const apart = await take(cloud, twoZones);
  const zoneOf = (snapshot: Snapshot): (string | null | undefined)[] => {
    const graph = new ResourceGraph(snapshot);
    return graph.neighbours(find(snapshot, "security_policy", "zone ruleset").ref, "out", "executes").map((node) => node.zone);
  };
  assert.deepEqual(zoneOf(apart), []);
  assert.ok(apart.unresolved.some((item) => item.edge === "executes" && item.status === "unknown"));
  cloud.rows("rulesets.zone_list", ZONE_A).push(managed);
  assert.deepEqual(zoneOf(await take(cloud, twoZones)), ["zone-a"]);
});

test("Access apps: registrations are not hosts, and an app's own policy is not missing", async () => {
  const snapshot = await take(edited("access.apps", ACCOUNT_A, { domain: "demo.example", policies: [{ id: "inline" }, { id: "gone", reusable: true }] }));
  const app = find(snapshot, "security_policy", "self_hosted access app").ref;
  assert.ok(!snapshot.edges.some((edge) => edge.to === app && edge.from === find(snapshot, "domain", "demo.example").ref));
  assert.ok(snapshot.gaps.some((gap) => gap.code === "link_missing" && gap.subject === app));
  assert.deepEqual(snapshot.unresolved.filter((item) => item.from === app).map((item) => item.status).sort(), ["missing", "unknown"]);
  const many = await take(edited("access.apps", ACCOUNT_A, { self_hosted_domains: ["app.demo.example", "*.demo.example"] }));
  assert.equal(dependentsOf(new ResourceGraph(many), find(many, "security_policy", "self_hosted access app").ref).status, "partial");
});

test("a zone that failed as a whole is missing from every list of its contents", async () => {
  const cloud = withZoneB(demoCloud());
  cloud.fault = ({ operation, path }) => (operation === "zones.get" && path["zone_id"] === ZONE_B ? fail("denied") : undefined);
  const inventory = inventoryOf(await take(cloud, twoZones));
  for (const kind of ["zone", "dns_record", "security_policy"] as const) {
    const answer = await inventory.list({ kind });
    assert.ok(answer.status === "partial" && !answer.complete && answer.gaps.some((gap) => gap.zone === "zone-b"), kind);
  }
});

test("incoming links are complete only if their reads were", async () => {
  const snapshot = await take(denied("workers.settings"));
  const bucket = find(snapshot, "r2_bucket").ref;
  const inventory = inventoryOf(snapshot);
  for (const answer of [await inventory.inspect({ ref: bucket }), await inventory.traverse({ ref: bucket, direction: "in" })]) {
    assert.ok(answer.status === "partial" && answer.gaps.some((gap) => gap.operation === "workers.settings"));
  }
  const whole = await inventoryOf(await take()).traverse({ ref: find(await take(), "d1_database").ref, direction: "in" });
  assert.equal(whole.status, "ok");
});

test("impact answers name every kind of missing evidence", async () => {
  const noDns = await take(denied("dns.list"));
  assert.equal(affectedBy(new ResourceGraph(noDns), { ref: find(noDns, "zone").ref, action: "delete" }).status, "partial");
  const strange = demoCloud();
  strange.rows("workers.settings", ACCOUNT_A, "worker-a").push({ type: "constructor", name: "NEW" });
  const unknown = await take(strange);
  assert.equal(workersDependingOn(new ResourceGraph(unknown), find(unknown, "d1_database").ref).status, "partial");
  const twice = demoCloud();
  const builds = twice.rows("builds.list", ACCOUNT_A, Buffer.from("tag-a").toString("hex").padEnd(32, "0"));
  builds.push({ ...builds[0], build_uuid: "build-3" });
  const ambiguous = await take(twice);
  assert.equal(dependentsOf(new ResourceGraph(ambiguous), ambiguous.nodes.find((node) => node.kind === "build")!.ref).status, "partial");
});

test("hostile records end as gaps, not as a crash", async () => {
  let deep: unknown = "x";
  for (let index = 0; index < 20_000; index += 1) deep = [deep];
  const cloud = demoCloud();
  cloud.rows("r2.objects", ACCOUNT_A, "bucket-a").push({ key: "reports/", name: 1 });
  cloud.fault = ({ operation }) => (operation === "kv.list" ? { ok: true, result: [{ id: "x", deep }], bytes: 1 } : operation === "r2.objects" ? ok([{ name: "reports/x" }]) : undefined);
  const snapshot = await take(cloud);
  assert.equal(snapshot.cells.find((cell) => cell.operation === "kv.list")?.state, "failed");
  assert.ok(snapshot.gaps.some((gap) => gap.operation === "r2.objects" && gap.code === "malformed"));
});

test("a page list ends only on proof", async () => {
  const rows = Array.from({ length: 120 }, (_, index) => ({ id: `kv-${index}`, title: `t${index}` }));
  const stateWith = async (info: (page: number) => object, size = 50): Promise<[string | undefined, number]> => {
    const cloud = demoCloud();
    cloud.fault = ({ operation, query }) => (operation === "kv.list" ? ok(rows.slice((Number(query["page"]) - 1) * size, Number(query["page"]) * size), info(Number(query["page"]))) : undefined);
    const snapshot = await take(cloud);
    return [snapshot.cells.find((cell) => cell.operation === "kv.list")?.state, snapshot.nodes.filter((node) => node.kind === "kv_namespace").length];
  };
  assert.deepEqual(await stateWith(() => ({})), ["complete", 120]);
  assert.deepEqual(await stateWith(() => ({ totalPages: 0 })), ["complete", 120]);
  const cloud = demoCloud();
  cloud.fault = ({ operation }) => (operation === "r2.list" ? { ok: true, result: { buckets: [{ name: "bucket-a" }] }, info: { cursor: 5 as never }, bytes: 1 } : undefined);
  assert.equal((await take(cloud)).cells.find((cell) => cell.operation === "r2.list")?.state, "partial");
});

test("small hostile files are refused quickly", () => {
  const started = performance.now();
  const key = "k".repeat(20_000);
  assert.throws(() => parseJsonc(`{"${key}":[${"1,".repeat(20_000)}]}`), { code: "invalid" });
  assert.throws(() => parseToml(`${key} = [${"1,".repeat(20_000)}]`), { code: "invalid" });
  assert.throws(() => parseJsonc(`"${"x".repeat(2_000_000)}"`), { code: "invalid" });
  assert.throws(() => parseToml(" ".repeat(2_000_000)), { code: "invalid" });
  assert.ok(performance.now() - started < 2000);
  assert.deepEqual(parseToml("[[a]]\n[a.b]\nx = 1\n[[a]]\n[a.b]\nx = 2\n").value, { a: [{ b: { x: 1 } }, { b: { x: 2 } }] });
  assert.equal(parseToml("[[a]]\n[[a]]\n[a.b]\nx = 2\n").lines.get("a.1.b.x"), 4);
  for (const broken of ["a = { b = 1 }\n[a]\nc = 2", "a = { b = 1 }\na.c = 2", "a = [{ b = 1 }]\n[[a]]"]) assert.throws(() => parseToml(broken), { code: "invalid" }, broken);
});

test("wrangler and workflow files are read as wrangler and the shell read them", () => {
  const read = (config: object) => readWrangler({ path: "w.jsonc", role: "product", account: "a", owner: "o" }, JSON.stringify(config));
  assert.deepEqual(read({ name: "site", pages_build_output_dir: "dist", env: { production: {} } }).map((item) => item.name), ["site", "site"]);
  const [, prod] = read({ name: "x", assets: { binding: "ASSETS", directory: "d" }, env: { prod: { queues: { consumers: [{ queue: "q", type: "http_pull" }] }, unsafe: { bindings: [{ name: "RAW", type: "new" }] }, migrations: [{ tag: "1", transferred_classes: [{ from: "A", from_script: "y", to: "Room" }] }] } } });
  assert.deepEqual(prod?.bindings.map((item) => item.name).sort(), ["ASSETS", "RAW"]);
  assert.equal(prod?.consumers[0]?.attrs["type"], "http_pull");
  assert.deepEqual(prod?.migrations[0]?.created.map((item) => item.name), ["Room"]);
  const workflow = readDeployWorkflow("d.yml", "options:\n  - a\n- name: run wrangler deploy\n- run: wrangler deploy -e production\n- run: wrangler deploy \\\n    --env 'staging'\n");
  assert.deepEqual(workflow.steps.map((step) => [step.environments, step.at.line]), [[["production"], 4], [["staging"], 5]]);
});

test("deleting a densely connected account is answered in one walk", async () => {
  const cloud = demoCloud();
  const names = Array.from({ length: 800 }, (_, index) => `ring-${index}`);
  cloud.list("workers.list", ACCOUNT_A, names.map((id) => ({ id })));
  for (const [index, name] of names.entries()) cloud.list("workers.settings", ACCOUNT_A, [{ type: "service", name: "NEXT", service: names[(index + 1) % names.length] }], name);
  const snapshot = await take(cloud);
  const graph = new ResourceGraph(snapshot);
  const started = performance.now();
  const answer = affectedBy(graph, { ref: find(snapshot, "account").ref, action: "delete" });
  assert.ok(answer.items.length >= 1600);
  assert.ok(performance.now() - started < 1000);
  assert.ok(!JSON.stringify(routesReaching(graph, find(snapshot, "worker", "ring-0").ref)).includes(CANARY));
});
