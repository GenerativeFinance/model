/** #65: identity, enumeration, isolation, queries. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { ATTRIBUTES } from "../../inventory/attributes.ts";
import { compareSnapshots } from "../../inventory/drift.ts";
import { isRef, refFor } from "../../inventory/identity.ts";
import { runIncrement } from "../../inventory/increment.ts";
import { operation, OPERATIONS } from "../../inventory/operations.ts";
import type { PolicyPort } from "../../inventory/ports.ts";
import { Inventory, type InventoryOptions } from "../../inventory/query.ts";
import { graphProblems, parseSnapshot, type Snapshot } from "../../inventory/snapshot.ts";
import { EDGE_RULES, RESOURCE_KINDS, type EdgeKind, type ResourceKind } from "../../inventory/types.ts";
import { storageAdapter } from "../../storage/read/index.ts";
import {
  ACCOUNT_A, ACCOUNT_B, adaptersWith, allowAll, CANARY, demoCloud, denyWhen, drawing, EPOCH, fail, fakeId, find, fixedClock, fullApprovals, ok, scan, scopeA, scopeB, seeded,
  shuffled, ZONE_A, type Json,
} from "./cloud.ts";

const open = (snapshot: Snapshot, extra: Partial<InventoryOptions> = {}): Inventory =>
  new Inventory({ snapshot, profile: "reader", policy: allowAll, clock: fixedClock(), maxAgeMs: 60_000, cursorKey: Buffer.alloc(32, 1), ...extra });

test("the vocabulary covers every kind and relationship the brief names", () => {
  for (const kind of ["account", "zone", "domain", "dns_record", "worker", "pages_project", "deployment", "version", "build", "route", "binding", "d1_database", "r2_bucket", "kv_namespace", "queue", "queue_consumer", "durable_object_namespace", "security_policy", "ai_service", "workflow", "container"]) {
    assert.ok((RESOURCE_KINDS as readonly string[]).includes(kind), kind);
  }
  assert.deepEqual(Object.keys(ATTRIBUTES).sort(), [...RESOURCE_KINDS].sort());
  for (const rule of Object.values(EDGE_RULES)) for (const kind of [...rule.from, ...rule.to]) assert.ok(RESOURCE_KINDS.includes(kind));
});

test("a full scan finds every synthetic resource and the exact relationships", async () => {
  const { snapshot } = await scan({ scope: scopeA({ approvals: fullApprovals }) });
  const kinds = new Set(snapshot.nodes.map((node) => node.kind));
  for (const kind of RESOURCE_KINDS) if (kind !== "config") assert.ok(kinds.has(kind), kind);
  assert.deepEqual(graphProblems(snapshot), []);
  const edges = drawing(snapshot);
  for (const expected of [
    "account:acct-a -owns-> zone:demo.example",
    "binding:QUEUE -targets-> queue:queue-a",
    "container:runner-a -backs-> durable_object_namespace:worker-a_Room",
    "d1_database:db-a -placed_in-> placement:jurisdiction:eu",
    "domain:www.demo.example -resolved_by-> dns_record:www.demo.example",
    "queue_consumer:worker consumer -dead_letters_to-> queue:queue-a-dlq",
    "route:api.demo.example/* -routes_to-> worker:worker-a",
    "security_policy:root ruleset -executes-> security_policy:custom ruleset",
    "version:v2 -built_from-> build:build 111111111111",
  ]) assert.ok(edges.includes(expected), expected);
  assert.ok(snapshot.cells.every((cell) => cell.state === "complete"));
});

test("no canary from names, contents, comments, authors or secrets reaches a snapshot", async () => {
  const { snapshot } = await scan({ scope: scopeA({ approvals: fullApprovals }) });
  const text = JSON.stringify(snapshot);
  assert.ok(!text.includes(CANARY));
  for (const id of [ACCOUNT_A, ACCOUNT_B, ZONE_A, fakeId("kv-a"), "d1-a"]) assert.ok(!text.includes(id), "provider id");
});

test("refs are bound to project, environment, account, zone and kind", () => {
  const base = { project: "p", env: "dev", account: "a", zone: null, kind: "worker", identity: "provider", id: "x" } as const;
  const refs = [base, { ...base, project: "q" }, { ...base, env: "prod" }, { ...base, account: "b" }, { ...base, zone: "z" }, { ...base, kind: "queue" as const }, { ...base, identity: "declared" as const }, { ...base, id: "y" }].map(refFor);
  assert.equal(new Set(refs).size, refs.length);
  assert.ok(refs.every(isRef));
  assert.equal(refFor({ ...base }), refs[0]);
});

test("scans in any page order and size give the same normalized content", async () => {
  const scope = scopeA({ approvals: fullApprovals });
  const { snapshot: first } = await scan({ scope });
  for (let seed = 1; seed <= 25; seed += 1) {
    const random = seeded(seed);
    const cloud = demoCloud();
    for (const id of ["workers.settings", "d1.list", "queues.list", "dns.list", "workers.versions", "workers.deployments", "pages.deployments"] as const) {
      for (const [owner, parent] of [[ACCOUNT_A, ""], [ACCOUNT_A, "worker-a"], [ACCOUNT_A, "site-a"], [ZONE_A, ""]] as const) {
        const rows = cloud.rows(id, owner, parent);
        rows.splice(0, rows.length, ...shuffled(rows, random));
      }
    }
    cloud.pageSize = 1 + Math.floor(random() * 4);
    const { snapshot } = await scan({ cloud, scope, clock: fixedClock(EPOCH + seed * 1000) });
    assert.equal(snapshot.contentDigest, first.contentDigest, `seed ${seed}`);
  }
});

const databases = (count: number): Json[] => Array.from({ length: count }, (_, index) => ({ uuid: `db-${index}`, name: `name-${index % 7}` }));
const onlyStorage = [storageAdapter()];

test("duplicate display names stay separate resources", async () => {
  const cloud = demoCloud().list("d1.list", ACCOUNT_A, databases(250));
  const { snapshot } = await scan({ cloud, adapters: onlyStorage });
  assert.equal(snapshot.nodes.filter((node) => node.kind === "d1_database").length, 250);
});

test("paging faults stop the read and are reported, never silently shortened", async (t) => {
  const cell = async (cloud: ReturnType<typeof demoCloud>, id = "d1.list", limits = {}): Promise<{ state: string; gap: string | undefined; nodes: number }> => {
    const { snapshot } = await scan({ cloud, adapters: onlyStorage, limits });
    return { state: snapshot.cells.find((item) => item.operation === id)?.state ?? "none", gap: snapshot.gaps.find((gap) => gap.operation === id)?.code, nodes: snapshot.nodes.filter((node) => node.kind === (id === "d1.list" ? "d1_database" : "r2_bucket")).length };
  };
  const big = (): ReturnType<typeof demoCloud> => demoCloud().list("d1.list", ACCOUNT_A, databases(250));
  await t.test("a page that repeats", async () => {
    const cloud = big();
    cloud.fault = ({ operation, query }) => (operation === "d1.list" && query["page"] === 2 ? ok(databases(100), { perPage: 100, totalCount: 250 }) : undefined);
    assert.deepEqual(await cell(cloud), { state: "partial", gap: "cursor_loop", nodes: 100 });
  });
  await t.test("a cursor that repeats", async () => {
    const cloud = demoCloud();
    cloud.fault = ({ operation, query }) => (operation === "r2.list" ? ok({ buckets: [{ name: `bucket-${String(query["cursor"] ?? "0")}` }] }, { cursor: "same" }) : undefined);
    assert.deepEqual(await cell(cloud, "r2.list"), { state: "partial", gap: "cursor_loop", nodes: 2 });
  });
  await t.test("a total that does not match", async () => {
    const cloud = big();
    cloud.fault = ({ operation, query }) => (operation === "d1.list" && query["page"] === 3 ? ok([], { perPage: 100, totalCount: 250 }) : undefined);
    assert.deepEqual(await cell(cloud), { state: "partial", gap: "count_mismatch", nodes: 200 });
  });
  await t.test("one id with two different records", async () => {
    const rows = databases(5);
    const cloud = demoCloud().list("d1.list", ACCOUNT_A, [...rows, { uuid: "db-0", name: "other" }]);
    assert.equal((await cell(cloud)).gap, "conflict");
  });
  await t.test("a failure in the middle", async () => {
    const cloud = big();
    cloud.fault = ({ operation, query }) => (operation === "d1.list" && query["page"] === 2 ? fail("rate_limited") : undefined);
    assert.deepEqual(await cell(cloud), { state: "partial", gap: "rate_limited", nodes: 100 });
  });
  await t.test("malformed records and pages", async () => {
    assert.deepEqual(await cell(demoCloud().list("d1.list", ACCOUNT_A, [{ uuid: "ok", name: "fine" }, { name: "no id" }, "text" as unknown as Json])), { state: "partial", gap: "malformed", nodes: 1 });
    const cloud = demoCloud();
    cloud.fault = ({ operation }) => (operation === "d1.list" ? ok("<html>") : undefined);
    assert.deepEqual(await cell(cloud), { state: "failed", gap: "malformed", nodes: 0 });
  });
  await t.test("page limit and deadline", async () => {
    assert.equal((await cell(big(), "d1.list", { maxPages: 2 })).gap, "page_limit");
    const clock = fixedClock();
    const cloud = big();
    cloud.fault = () => void (clock.at += 1000);
    const { snapshot } = await scan({ cloud, clock, adapters: onlyStorage, limits: { deadlineMs: 1500 } });
    assert.ok(snapshot.gaps.some((gap) => gap.code === "timeout"));
  });
  await t.test("an exception whose message holds a secret", async () => {
    const cloud = demoCloud();
    cloud.fault = ({ operation }) => (operation === "d1.list" ? "throw" : undefined);
    const { snapshot } = await scan({ cloud, adapters: onlyStorage });
    assert.ok(!JSON.stringify(snapshot).includes(CANARY));
    assert.ok(snapshot.gaps.some((gap) => gap.code === "internal"));
  });
});

test("a denied enumeration makes no call and says so", async () => {
  const cloud = demoCloud();
  const { snapshot } = await scan({ cloud, policy: denyWhen((request) => request.kind === "d1_database") });
  assert.ok(cloud.calls.every((call) => !call.operation.startsWith("d1.")));
  assert.equal(snapshot.cells.find((cell) => cell.operation === "d1.list")?.state, "denied");
  const listed = await open(snapshot).list({ kind: "d1_database" });
  assert.ok(listed.status === "partial" && !listed.complete && listed.data.length === 0 && listed.gaps.some((gap) => gap.code === "denied"));
});

test("a policy that throws, or answers anything but true, denies", async () => {
  for (const authorize of [() => { throw new Error("down"); }, () => ({ allow: "yes" }), () => null, () => ({}), async () => Promise.reject(new Error("down"))]) {
    const cloud = demoCloud();
    const { snapshot } = await scan({ cloud, policy: { authorize } as unknown as PolicyPort });
    assert.equal(cloud.calls.length, 0);
    assert.equal(snapshot.nodes.length, 0);
  }
});

test("a revoked profile is refused before any call", async () => {
  const cloud = demoCloud();
  await assert.rejects(scan({ cloud, scope: scopeA({ revoked: true }) }), { code: "denied" });
  assert.equal(cloud.calls.length, 0);
});

test("in a shared account nothing is listed and only allow-listed ids are read", async () => {
  const cloud = demoCloud();
  cloud.rows("d1.list", ACCOUNT_A).push({ uuid: "foreign-db", name: CANARY });
  cloud.item("d1.get", ACCOUNT_A, { uuid: "d1-a", name: "db-a" }, "d1-a");
  const scope = scopeA({ accounts: [{ alias: "acct-a", id: ACCOUNT_A, env: "dev", isolation: "shared", zones: [], allow: { d1_database: ["d1-a"] } }] });
  const { snapshot, withheld } = await scan({ cloud, scope });
  const listing = cloud.calls.filter((call) => call.operation.endsWith(".list") || ["pages.projects", "access.apps", "access.policies", "gateway.rules", "ai.models", "workers.domains", "rulesets.account_list"].includes(call.operation));
  assert.deepEqual(listing, []);
  assert.deepEqual(snapshot.nodes.map((node) => node.label).sort(), ["acct-a", "db-a"]);
  assert.equal(withheld, 0);
  assert.ok(snapshot.gaps.some((gap) => gap.code === "listing_blocked" && gap.kind === "kv_namespace"));
});

test("an allow-list on a dedicated account hides the rest and reports it to the operator only", async () => {
  const cloud = demoCloud();
  cloud.rows("d1.list", ACCOUNT_A).push({ uuid: "foreign-db", name: CANARY });
  const [account] = scopeA().accounts;
  const { snapshot, withheld } = await scan({ cloud, scope: scopeA({ accounts: [{ ...account!, allow: { d1_database: ["d1-a"] } }] }) });
  assert.equal(withheld, 1);
  assert.ok(!JSON.stringify(snapshot).includes(CANARY));
  // A binding to a hidden database says only that its target is hidden.
  cloud.rows("workers.settings", ACCOUNT_A, "worker-a").push({ type: "d1", name: "OTHER", database_id: "foreign-db" });
  const { snapshot: next } = await scan({ cloud, scope: scopeA({ accounts: [{ ...account!, allow: { d1_database: ["d1-a"] } }] }) });
  const hidden = next.unresolved.find((item) => item.from === find(next, "binding", "OTHER").ref);
  assert.equal(hidden?.status, "hidden");
  assert.ok(!JSON.stringify(next).includes("foreign-db"));
});

test("a zone that moved to another account is not read further", async () => {
  const cloud = demoCloud().item("zones.get", ZONE_A, { id: ZONE_A, name: CANARY, account: { id: ACCOUNT_B } });
  const { snapshot } = await scan({ cloud });
  assert.ok(snapshot.gaps.some((gap) => gap.code === "ownership_mismatch"));
  assert.ok(!cloud.calls.some((call) => call.operation === "dns.list"));
  assert.ok(!JSON.stringify(snapshot).includes(CANARY));
});

test("scope validation refuses ambiguous grants", async () => {
  const [account] = scopeA().accounts;
  for (const accounts of [[account!, account!], [{ ...account!, id: "" }], [{ ...account!, alias: "Bad Alias" }], [{ ...account!, zones: [...account!.zones, ...account!.zones] }], [{ ...account!, allow: { nonsense: [] } as never }]]) {
    await assert.rejects(scan({ scope: scopeA({ accounts }) }), { code: "invalid" });
  }
});

test("list pages with bound cursors", async () => {
  const cloud = demoCloud().list("d1.list", ACCOUNT_A, databases(250));
  const { snapshot } = await scan({ cloud });
  const inventory = open(snapshot);
  const seen: string[] = [];
  let cursor: string | undefined;
  do {
    const page = await inventory.list({ kind: "d1_database", limit: 40, ...(cursor === undefined ? {} : { cursor }) });
    assert.ok(page.status !== "error");
    seen.push(...page.data.map((item) => item.ref));
    cursor = page.nextCursor ?? undefined;
  } while (cursor !== undefined);
  assert.equal(seen.length, 250);
  assert.equal(new Set(seen).size, 250);

  const first = await inventory.list({ kind: "d1_database", limit: 40 });
  assert.ok(first.status !== "error" && first.nextCursor !== null);
  const replay = { kind: "d1_database", cursor: first.nextCursor } as const;
  const refused = { status: "error", error: { code: "invalid" } };
  assert.deepEqual(await open(snapshot, { profile: "someone-else" }).list(replay), refused);
  assert.deepEqual(await open(snapshot, { cursorKey: Buffer.alloc(32, 2) }).list(replay), refused);
  assert.deepEqual(await inventory.list({ ...replay, kind: "queue" }), refused);
  assert.deepEqual(await inventory.list({ ...replay, account: "acct-a" }), refused);
  for (const broken of ["", ".", "x.y", `${first.nextCursor}x`, first.nextCursor.slice(1), "a".repeat(5000)]) assert.deepEqual(await inventory.list({ kind: "d1_database", cursor: broken }), refused);
  for (const limit of [0, 101, 1.5, Number.NaN]) assert.deepEqual(await inventory.list({ kind: "d1_database", limit }), refused);
});

test("paged searches recheck current authority and both endpoints withhold foreign coverage", async () => {
  const hiddenAccount = "secondary-private";
  const cloud = demoCloud().list("d1.list", ACCOUNT_A, ["db-a", "db-b", "db-c"].map((name) => ({ uuid: name, name })));
  cloud.fault = ({ operation, path }) => operation === "d1.list" && path["account_id"] === ACCOUNT_B ? fail("timeout") : undefined;
  const scope = scopeA({ accounts: [...scopeA().accounts, { ...scopeB.accounts[0]!, alias: hiddenAccount }] });
  const { snapshot } = await scan({ cloud, scope });
  assert.ok(snapshot.gaps.some((gap) => gap.account === hiddenAccount && gap.code === "timeout"));
  const revoked = find(snapshot, "d1_database", "db-b").ref;
  let deny = false;
  const inventory = open(snapshot, { policy: denyWhen((request) => request.account === hiddenAccount || (deny && request.ref === revoked)) });
  const request = { kinds: ["d1_database"], text: "db-", limit: 1 } as const;
  const first = await inventory.search(request);
  assert.ok(first.status !== "error" && first.nextCursor !== null);
  assert.deepEqual(first.data.map(({ label }) => label), ["db-a"]);
  deny = true;
  const second = await inventory.search({ ...request, cursor: first.nextCursor });
  assert.ok(second.status !== "error");
  assert.deepEqual(second.data.map(({ label }) => label), ["db-c"]);
  assert.equal(second.nextCursor, null);
  const list = await inventory.list({ kind: "d1_database" });
  assert.ok(list.status !== "error");
  assert.deepEqual(list.data.map(({ label }) => label), ["db-a", "db-c"]);
  for (const result of [first, second, list, await inventory.list({ kind: "d1_database", account: hiddenAccount })]) {
    assert.ok(!JSON.stringify(result).includes(hiddenAccount));
  }
});

test("search is literal, case-insensitive and bounded", async () => {
  const cloud = demoCloud().list("d1.list", ACCOUNT_A, [{ uuid: "1", name: "Orders" }, { uuid: "2", name: "orders-archive" }, { uuid: "3", name: "a.b" }, { uuid: "4", name: "axb" }, { uuid: "5", name: "100%" }]);
  const { snapshot } = await scan({ cloud });
  const inventory = open(snapshot);
  const labels = async (text: string, mode?: "contains"): Promise<string[]> => {
    const found = await inventory.search({ kinds: ["d1_database"], text, ...(mode === undefined ? {} : { mode }) });
    assert.ok(found.status !== "error");
    return found.data.map((item) => item.label);
  };
  assert.deepEqual(await labels("ORDERS"), ["Orders", "orders-archive"]);
  assert.deepEqual(await labels("a.b"), ["a.b"]);
  assert.deepEqual(await labels(".*"), []);
  assert.deepEqual(await labels("%", "contains"), ["100%"]);
  assert.deepEqual(await labels("archive", "contains"), ["orders-archive"]);
  const hosts = await inventory.search({ kinds: ["domain"], text: "www.demo" });
  assert.ok(hosts.status !== "error" && hosts.data.length === 1);
  for (const request of [{ kinds: ["d1_database"], text: "" }, { kinds: ["d1_database"], text: "x".repeat(65) }, { kinds: [], text: "x" }, { kinds: ["nope"], text: "x" }]) {
    assert.equal((await inventory.search(request as never)).status, "error");
  }
});

test("inspect and traverse hide denied neighbours and say that something is missing", async () => {
  const { snapshot } = await scan();
  const worker = find(snapshot, "worker");
  const database = find(snapshot, "d1_database");
  const all = await open(snapshot).inspect({ ref: worker.ref });
  assert.ok(all.status !== "error" && all.data.edges.some((edge) => edge.kind === "routes_to" && edge.direction === "in"));
  const reached = await open(snapshot).traverse({ ref: database.ref, direction: "in" });
  assert.ok(reached.status !== "error");
  assert.deepEqual(reached.data.visits.filter((visit) => visit.resource.kind === "worker").map((visit) => visit.via), [["targets", "has_binding"]]);

  const policy = denyWhen((request) => request.kind === "route" || request.kind === "binding");
  const limited = await open(snapshot, { policy }).inspect({ ref: worker.ref });
  assert.ok(limited.status === "partial" && !limited.data.edges.some((edge) => edge.other.kind === "route" || edge.other.kind === "binding"));
  assert.ok(limited.gaps.some((gap) => gap.code === "target_hidden"));
  const blocked = await open(snapshot, { policy }).traverse({ ref: database.ref, direction: "in" });
  assert.ok(blocked.status === "partial" && blocked.data.visits.length === 0 && blocked.gaps.some((gap) => gap.code === "target_hidden"));
});

test("scoped reverse paths match exact dependency identities across adapters", async () => {
  const { snapshot } = await scan({ scope: scopeA({ approvals: fullApprovals }) });
  const inventory = open(snapshot);
  const worker = find(snapshot, "worker");
  const paths: readonly [ResourceKind, string, ResourceKind, string, readonly EdgeKind[]][] = [
    ["d1_database", "db-a", "worker", "worker-a", ["targets", "has_binding"]],
    ["r2_bucket", "bucket-a", "worker", "worker-a", ["targets", "has_binding"]],
    ["kv_namespace", "cache-a", "worker", "worker-a", ["targets", "has_binding"]],
    ["queue", "queue-a", "worker", "worker-a", ["targets", "has_binding"]],
    ["durable_object_namespace", "worker-a_Room", "worker", "worker-a", ["targets", "has_binding"]],
    ["ai_service", "index-a", "worker", "worker-a", ["targets", "has_binding"]],
    ["worker", "worker-a", "route", "api.demo.example/*", ["routes_to"]],
    ["pages_project", "site-a", "dns_record", "www.demo.example", ["points_to"]],
    ["security_policy", "access policy", "domain", "app.demo.example", ["executes", "protected_by"]],
  ];
  for (const [kind, label, dependentKind, dependentLabel, via] of paths) {
    const target = find(snapshot, kind, label);
    const dependent = find(snapshot, dependentKind, dependentLabel);
    const result = await inventory.traverse({ ref: target.ref, direction: "in", edges: via });
    assert.ok(result.status !== "error");
    const visit = result.data.visits.find(({ resource }) => resource.ref === dependent.ref);
    assert.deepEqual(visit?.via, via, label);
    assert.equal(visit?.depth, via.length, label);
  }
  const ai = find(snapshot, "ai_service", "@cf/demo/model");
  const callers = await inventory.traverse({ ref: ai.ref, direction: "in" });
  assert.ok(callers.status === "partial" && !callers.complete);
  assert.deepEqual(callers.data.visits, []);
  assert.ok(callers.gaps.some(({ code, operation }) => code === "link_missing" && operation === "ai.models"));
  const outward = await inventory.traverse({ ref: worker.ref, direction: "out" });
  assert.ok(outward.status !== "error" && outward.data.visits.some(({ resource }) => resource.label === "AI"));
  assert.ok(!outward.data.visits.some(({ resource }) => resource.ref === ai.ref));
});

test("depth limits and policy gaps remain distinct during scoped traversal", async () => {
  const { snapshot } = await scan();
  const database = find(snapshot, "d1_database");
  const binding = find(snapshot, "binding", "DB");
  const worker = find(snapshot, "worker");
  const seen: string[] = [];
  let denied: string | null = null;
  const inventory = open(snapshot, { policy: { authorize: async ({ ref }) => {
    if (ref !== null) seen.push(ref);
    return { allow: ref !== denied };
  } } });
  const request = { ref: database.ref, direction: "in", edges: ["targets", "has_binding"] } as const;

  const bounded = await inventory.traverse({ ...request, maxDepth: 1 });
  assert.ok(bounded.status === "partial");
  assert.deepEqual(bounded.data.visits.map(({ resource }) => resource.ref), [binding.ref]);
  assert.ok(bounded.gaps.some(({ code }) => code === "page_limit"));
  assert.ok(!bounded.gaps.some(({ code }) => code === "target_hidden"));
  assert.deepEqual(seen, [database.ref, binding.ref]);

  seen.length = 0;
  denied = binding.ref;
  const blocked = await inventory.traverse(request);
  assert.ok(blocked.status === "partial" && blocked.gaps.some(({ code }) => code === "target_hidden"));
  assert.deepEqual(blocked.data.visits, []);
  assert.deepEqual(seen, [database.ref, binding.ref], "policy does not need to ask about dependents beyond a withheld node");
  assert.ok(!JSON.stringify(blocked).includes(worker.ref));

  denied = null;
  const allowed = await inventory.traverse(request);
  assert.ok(allowed.status !== "error" && allowed.data.visits.some(({ resource }) => resource.ref === worker.ref));
});

test("scoped traversal bounds policy decisions even when all adjacent candidates are denied", async () => {
  const count = 1_002;
  const cloud = demoCloud().list("workers.settings", ACCOUNT_A,
    Array.from({ length: count }, (_, i) => ({ type: "plain_text", name: `BINDING_${i}` })), "worker-a");
  const { snapshot } = await scan({ cloud });
  assert.equal(snapshot.nodes.filter(({ kind }) => kind === "binding").length, count);
  const worker = find(snapshot, "worker");
  const request = { ref: worker.ref, direction: "out", edges: ["has_binding"] } as const;
  const seen = new Set<string>();
  const inventory = open(snapshot, { policy: { authorize: ({ ref }) => {
    assert.ok(ref !== null && !seen.has(ref));
    seen.add(ref);
    return { allow: ref === worker.ref };
  } } });
  const denied = await inventory.traverse(request);
  assert.ok(denied.status === "partial");
  assert.deepEqual(denied.data.visits, []);
  assert.equal(seen.size, 1_001, "one root authorization and at most 1,000 candidate decisions");
  assert.deepEqual(denied.gaps.map(({ code }) => code).sort(), ["page_limit", "target_hidden"]);

  const allowed = await open(snapshot).traverse(request);
  assert.ok(allowed.status === "partial" && allowed.data.visits.length === 1_000);
  assert.deepEqual(allowed.gaps.map(({ code }) => code), ["page_limit"]);
});

test("multi-root walks skip withheld and repeated roots", async () => {
  const { snapshot } = await scan();
  const graph = open(snapshot).graph;
  const database = find(snapshot, "d1_database");
  const binding = find(snapshot, "binding", "DB");
  const bucket = find(snapshot, "r2_bucket");
  const checked: string[] = [];
  const walk = graph.dependents([database.ref, database.ref, bucket.ref], { visible: (node) => {
    checked.push(node.ref);
    return node.ref !== database.ref;
  } });
  assert.equal(walk.withheld, true);
  assert.deepEqual(walk.visits.map(({ node }) => node.ref), graph.dependents(bucket.ref).visits.map(({ node }) => node.ref));
  assert.equal(checked.filter((ref) => ref === database.ref).length, 1);
  assert.ok(!checked.includes(binding.ref));
});

test("a partial account refresh cannot borrow identically named binding targets from another account", async () => {
  const scope = scopeA({ accounts: [...scopeA().accounts, ...scopeB.accounts] });
  const cloud = demoCloud()
    .list("d1.list", ACCOUNT_B, [{ uuid: "d1-a", name: "db-a" }])
    .list("workers.settings", ACCOUNT_B, [{ type: "d1", name: "DB", database_id: "d1-a" }], "worker-a");
  const base = (await scan({ scope, cloud })).snapshot;
  const local = (snapshot: Snapshot, kind: ResourceKind, account: string, label: string) => {
    const found = snapshot.nodes.filter((node) => node.kind === kind && node.account === account && node.label === label);
    assert.equal(found.length, 1);
    return found[0]!;
  };
  const dbA = local(base, "d1_database", "acct-a", "db-a");
  const dbB = local(base, "d1_database", "acct-b", "db-a");
  const workerB = local(base, "worker", "acct-b", "worker-a");
  assert.notEqual(dbA.ref, dbB.ref);
  assert.deepEqual(open(base).graph.dependents(dbB.ref).visits.filter(({ node }) => node.kind === "worker").map(({ node }) => node.ref), [workerB.ref]);

  cloud.fault = (request) => request.operation === "d1.list" && request.path["account_id"] === ACCOUNT_A ? fail("timeout") : undefined;
  cloud.calls.length = 0;
  const clock = fixedClock(EPOCH + 1_000);
  const { snapshot } = await runIncrement({ scope, provider: cloud, policy: allowAll, clock, integration: "mock", base, accounts: ["acct-a"] }, adaptersWith());
  assert.ok(cloud.calls.every(({ path }) => path["account_id"] !== ACCOUNT_B));
  assert.deepEqual(snapshot.nodes.filter(({ account }) => account === "acct-b"), base.nodes.filter(({ account }) => account === "acct-b"));
  const full = (await scan({ scope, cloud, clock })).snapshot;
  assert.equal(snapshot.contentDigest, full.contentDigest);
  const drift = compareSnapshots(base, snapshot);
  assert.ok(drift.unknown.some(({ ref }) => ref === dbA.ref));
  assert.ok(!drift.removed.some(({ ref }) => ref === dbA.ref));

  const inventory = open(snapshot, { clock, policy: denyWhen(({ account }) => account === "acct-b") });
  const workerA = local(snapshot, "worker", "acct-a", "worker-a");
  const result = await inventory.traverse({ ref: workerA.ref, direction: "out" });
  assert.ok(result.status === "partial" && result.gaps.some(({ kind }) => kind === "d1_database"));
  assert.ok(!result.data.visits.some(({ resource }) => resource.account === "acct-b"));
  assert.equal((await inventory.traverse({ ref: dbB.ref, direction: "in" })).status, "error");
});

test("a stale index is marked, also when its clock is in the future", async () => {
  const { snapshot } = await scan();
  for (const at of [EPOCH + 61_000, EPOCH - 1]) {
    const result = await open(snapshot, { clock: fixedClock(at) }).list({ kind: "worker" });
    assert.ok(result.status === "partial" && result.evidence.stale);
  }
  const fresh = await open(snapshot).list({ kind: "worker" });
  assert.ok(fresh.status === "ok" && !fresh.evidence.stale && fresh.evidence.integration === "mock" && fresh.evidence.plane === "observed");
});

test("1,000 foreign, unknown, malformed and revoked lookups all get the same denial", async () => {
  const { snapshot: mine } = await scan();
  const { snapshot: theirs } = await scan({ scope: scopeB });
  const foreign = theirs.nodes.map((node) => node.ref);
  // Same Worker label in both projects, different handles.
  assert.ok(!foreign.includes(find(mine, "worker", "worker-a").ref));
  const inventory = open(mine);
  const revoked = open(mine, { policy: denyWhen(() => true) });
  const own = mine.nodes.map((node) => node.ref);
  const random = seeded(65);
  const denied = JSON.stringify({ status: "error", error: { code: "denied" } });
  const answers = new Set<string>();
  for (let index = 0; index < 1000; index += 1) {
    const pick = Math.floor(random() * 4);
    const ref = [
      foreign[index % foreign.length] as string,
      `ref_${Array.from({ length: 40 }, () => Math.floor(random() * 16).toString(16)).join("")}`,
      ["", "worker-a", ACCOUNT_B, "../acct-b", null, { ref: own[0] }, "REF_" + "a".repeat(40)][index % 7] as string,
      own[index % own.length] as string,
    ][pick] as string;
    const target = pick === 3 ? revoked : inventory;
    const request = index % 3;
    const result = request === 0 ? await target.inspect({ ref }) : request === 1 ? await target.traverse({ ref, direction: "in" }) : await target.list({ kind: "binding", parentRef: ref });
    answers.add(JSON.stringify(result));
  }
  assert.deepEqual([...answers], [denied]);
});

test("100 random estates are inventoried without loss, duplicates or foreign rows", async () => {
  for (let seed = 1; seed <= 100; seed += 1) {
    const random = seeded(seed);
    const cloud = demoCloud();
    cloud.pageSize = 1 + Math.floor(random() * 9);
    const expected: string[] = [];
    for (const [id, kind, key, label] of [["d1.list", "d1_database", "uuid", "name"], ["queues.list", "queue", "queue_id", "queue_name"], ["kv.list", "kv_namespace", "id", "title"], ["r2.list", "r2_bucket", "name", "name"]] as const) {
      const count = Math.floor(random() * 30);
      const rows = Array.from({ length: count }, (_, index) => ({ [key]: `${kind}-${index}`, [label]: label === key ? `${kind}-${index}` : `${kind}-label-${index % 5}` }));
      cloud.list(id, ACCOUNT_A, shuffled(rows, random));
      cloud.list(id, ACCOUNT_B, [{ [key]: `foreign-${seed}`, [label]: CANARY }]);
      for (const row of rows) expected.push(refFor({ project: "demo-gefi", env: "dev", account: "acct-a", zone: null, kind, identity: "provider", id: row[key] as string }));
    }
    const { snapshot } = await scan({ cloud, adapters: onlyStorage });
    const kinds = ["d1_database", "queue", "kv_namespace", "r2_bucket"];
    assert.deepEqual(snapshot.nodes.filter((node) => kinds.includes(node.kind)).map((node) => node.ref).sort(), expected.sort(), `seed ${seed}`);
    assert.ok(!JSON.stringify(snapshot).includes(CANARY));
    assert.ok(cloud.calls.every((call) => call.path["account_id"] === ACCOUNT_A));
  }
});

test("a stored snapshot survives a round trip and refuses damage", async () => {
  const { snapshot } = await scan();
  const text = JSON.stringify(snapshot);
  assert.deepEqual(parseSnapshot(text), JSON.parse(text));
  assert.throws(() => parseSnapshot(text.replace("demo.example", "evil.example")), { code: "conflict" });
  for (const broken of ["", "[]", "{}", text.slice(0, -10), JSON.stringify({ ...snapshot, schema: "cf-discovery.snapshot/0" }), JSON.stringify({ ...snapshot, nodes: null })]) assert.throws(() => parseSnapshot(broken), { code: "invalid" });
});

test("only GET requests are used, except for the fixed schema statement", async () => {
  for (const [id, entry] of Object.entries(OPERATIONS)) assert.equal(entry.method, id === "d1.schema" ? "POST" : "GET");
  const cloud = demoCloud();
  await scan({ cloud, scope: scopeA({ approvals: fullApprovals }) });
  for (const call of cloud.calls) assert.notEqual(operation(call.operation).status, "not_used", call.operation);
});
