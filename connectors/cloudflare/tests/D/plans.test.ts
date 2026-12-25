import assert from "node:assert/strict";
import { test } from "node:test";
import { CATALOGUE, capabilityFor, lookup } from "../../plans/catalogue.ts";
import { canonical, digest } from "../../plans/core.ts";
import { compilePlan, intact, stateDigest } from "../../plans/plan.ts";
import type { ChangeRequest } from "../../plans/plan.ts";
import { validatePlan } from "../../plans/validate.ts";
import { World } from "../../release/certification/world.ts";
import { copy, fixture, refuses } from "./helpers.ts";

const KV = { ref: "ref-kv", kind: "kv_namespace", action: "update", desired: { name: "cache-b" } } as const;
const request = (world: World, more: object = {}): any => ({
  project: "demo-gefi", environment: "dev", account: "acct-a", actor: "planner", manager: "connector:demo", source: { kind: "manual", digest: null },
  artifactDigest: null, costCeilingMicrousd: 10, dataRecoveryPlan: null, createdAt: world.now, expiresAt: "2026-01-01T01:00:00Z",
  changes: [{ ...KV, baseDigest: stateDigest(world.cloud.observe("ref-kv")!), region: null, dependsOn: [], estimate: { microusd: 1, source: "rates" }, restore: null, retention: null }], ...more,
});
const codes = (world: World, changes: readonly Partial<ChangeRequest>[], more = {}): string[] =>
  validatePlan(world.plan(changes, more), world.cloud, world.policy, world.now, world.preflights()).blockers.map((item) => item.code);
const reversed = (value: any): any =>
  Array.isArray(value) ? value.map(reversed) : value !== null && typeof value === "object" ? Object.fromEntries(Object.entries(value).reverse().map(([key, item]) => [key, reversed(item)])) : value;

test("the same request gives the same digest in any key order and from any change order", () => {
  const world = new World();
  const plan = compilePlan(request(world), world.cloud);
  assert.equal(compilePlan(reversed(request(world)), world.cloud).planDigest, plan.planDigest);
  const two = [KV, { ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } }];
  assert.equal(world.plan(two).planDigest, world.plan([...two].reverse()).planDigest);
});

test("a change of account, artifact, manager, cost, actor, expiry or content gives another plan", () => {
  const world = new World();
  const digests = [{}, { account: "acct-b" }, { artifactDigest: digest("x") }, { manager: "terraform:edge" }, { costCeilingMicrousd: 11 }, { actor: "someone" }, { expiresAt: "2026-01-01T02:00:00Z" }]
    .map((more) => compilePlan(request(world, more), world.cloud).planDigest);
  assert.equal(new Set(digests).size, digests.length);
  const plan = compilePlan(request(world), world.cloud);
  refuses("plan_changed", () => intact({ ...plan, risk: "low", account: "acct-b" }));
});

test("every plan states what the reviewer needs", () => {
  const world = new World({ environment: "prod" });
  const plan = world.plan(world.releaseOf([5, 100]));
  assert.equal(plan.approval.capability, "H");
  assert.equal(plan.risk, "high");
  assert.deepEqual(plan.affected, ["ref-a", "ref-b"]);
  assert.equal(plan.cost.estimatedMicrousd, 2000);
  assert.equal(plan.artifactDigest, world.manifest.manifest_digest);
  assert.equal(plan.recovery.codeRollbackRestoresData, false);
  for (const change of plan.changes) {
    assert.ok(change.expected !== null && change.desired !== null && change.owner === "connector:demo");
    assert.equal(change.recovery.strategy, "previous_version");
  }
});

test("malformed, unknown, unsafe and stale requests are refused", () => {
  const world = new World();
  const one = (more: object): any => request(world, { changes: [{ ...request(world).changes[0], ...more }] });
  refuses("invalid", () => compilePlan({ ...request(world), force: true }, world.cloud));
  refuses("invalid", () => compilePlan(one({ url: "https://x.example" }), world.cloud));
  refuses("invalid", () => compilePlan(one({ desired: { name: "a", sql: "x" } }), world.cloud));
  refuses("invalid", () => compilePlan(request(world, { createdAt: "2026-02-30T00:00:00Z" }), world.cloud));
  refuses("unsupported_action", () => compilePlan(one({ action: "purge" }), world.cloud));
  refuses("unsupported_action", () => compilePlan(one({ kind: "zone" }), world.cloud));
  refuses("stale_base", () => compilePlan(one({ baseDigest: digest("old") }), world.cloud));
  refuses("nothing_to_change", () => compilePlan(one({ desired: { name: "cache-a" } }), world.cloud));
  refuses("target_kind_differs", () => compilePlan(one({ ref: "ref-queue" }), world.cloud));
  refuses("target_missing", () => compilePlan(one({ ref: "ref-nowhere" }), world.cloud));
  refuses("duplicate_target", () => world.plan([KV, KV]));
  refuses("dependency_unknown", () => world.plan([{ ...KV, dependsOn: ["ref-dns"] }]));
  refuses("dependency_cycle", () => world.plan([{ ...KV, dependsOn: ["ref-queue"] }, { ref: "ref-queue", kind: "queue", action: "update", dependsOn: ["ref-kv"], desired: { name: "queue-a", retentionSeconds: 60, deliveryDelaySeconds: 0 } }]));
  refuses("already_exists", () => world.plan([{ ...KV, action: "create" }]));
});

test("a removal, a migration and a lifecycle change each stand alone", () => {
  const world = new World({ applied: 1 });
  refuses("bulk_retire_refused", () => world.plan([{ ref: "ref-dns-old", kind: "dns_record", action: "retire" }, KV]));
  const journal = world.journals["ref-db"]!;
  const desired = { from: 1, to: 2, journalDigest: journal.prefixes[2]!, pending: [{ name: journal.migrations[1]!.name, digest: journal.migrations[1]!.digest }] };
  refuses("migration_not_alone", () => world.plan([{ ref: "ref-db", kind: "d1_database", action: "migrate", desired }, KV]));
});

test("validation names every blocker and writes nothing", () => {
  const world = new World();
  assert.deepEqual(codes(world, [KV]), []);
  for (const [field, value, code] of [["project", "demo-x", "wrong_project"], ["environment", "prod", "wrong_environment"], ["account", "acct-b", "wrong_account"], ["managers", [], "manager_not_allowed"], ["enabled", [], "operation_disabled"], ["maxAffected", 0, "blast_radius_too_large"], ["maxPlanSeconds", 60, "plan_lives_too_long"]] as const) {
    const other = new World();
    other.policy = { ...other.policy, [field]: value };
    assert.deepEqual(codes(other, [KV]), [code]);
  }
  const plan = world.plan([KV]);
  const check = (now = world.now): string[] => validatePlan(plan, world.cloud, world.policy, now, world.preflights()).blockers.map((item) => item.code);
  assert.deepEqual(check("2025-12-31T23:59:59Z"), ["plan_from_the_future"]);
  assert.deepEqual(check("2026-01-01T04:00:00Z"), ["plan_expired"]);
  world.cloud.meddle("ref-kv", { revision: 9 });
  assert.deepEqual(check(), ["remote_changed"]);
  world.cloud.meddle("ref-kv", { revision: 1, identity: digest("another object behind the same alias") });
  assert.deepEqual(check(), ["alias_changed", "remote_changed"]);
  world.cloud.meddle("ref-kv", null);
  assert.deepEqual(check(), ["target_missing"]);
  assert.equal(world.cloud.commands, 0);
});

test("the catalogue uses only write rows of the register, and none without a confirmed permission", () => {
  const rows: { operation: string; permission: string }[] = fixture("register.json").rows;
  for (const item of CATALOGUE) {
    const found = rows.filter((row) => row.operation === item.operation && row.permission !== "D1 Read");
    assert.equal(found.length, 1, item.operation);
    assert.equal(item.status === "unconfirmed", found[0]!.permission === "unconfirmed", item.operation);
  }
  refuses("operation_unconfirmed", () => lookup("r2_bucket", "update"));
});

test("only settings, releases and storage in dev get by without class H, and removal is always X", () => {
  for (const item of CATALOGUE) {
    assert.equal(capabilityFor(item, "prod") === "D" || capabilityFor(item, "staging") === "D", false);
    assert.equal(capabilityFor(item, "dev") === "X", item.action === "retire");
    if (capabilityFor(item, "dev") === "D") assert.ok(["settings", "release", "storage"].includes(item.group) && item.action !== "rollback");
  }
});

test("a plan shows no address, rule text or credential, and a credential is refused without being repeated", () => {
  const world = new World();
  const plan = world.plan([{ ref: "ref-dns", kind: "dns_record", action: "update", desired: { type: "CNAME", name: "app.demo.example", content: "origin-7.demo.example", ttl: 120, proxied: false } }]);
  assert.equal(canonical(plan.changes[0]!.diff).includes("origin-7"), false);
  assert.ok(plan.changes[0]!.reasons.includes("exposes_origin"));
  const secret = ["ghp", "A1b2C3d4E5f6G7h8I9j0K1l2"].join("_");
  try {
    world.plan([{ ...KV, desired: { name: secret } }]);
    assert.fail("accepted");
  } catch (error) {
    assert.equal((error as { code?: string }).code, "secret_in_input");
    assert.equal(String((error as Error).stack).includes(secret), false);
  }
});

test("canonical text accepts plain JSON only", () => {
  assert.equal(canonical({ b: 1, a: ["é", null] }), '{"a":["é",null],"b":1}');
  for (const bad of [1.5, NaN, undefined, () => 1, new Date(0), 2 ** 60]) assert.throws(() => canonical({ bad }));
  assert.equal(copy({ a: 1 }).a, 1);
});
