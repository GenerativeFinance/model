// Session C's scan of a synthetic account, joined with this connector's own records of versions. integration: mock
import assert from "node:assert/strict";
import { test } from "node:test";
import { ResourceGraph } from "../../inventory/graph.ts";
import { planInventory } from "../../inventory/identities.ts";
import type { HandleBinding } from "../../inventory/identities.ts";
import { digest, later } from "../../plans/core.ts";
import type { Json, JsonObject } from "../../plans/core.ts";
import type { ChangeRequest } from "../../plans/plan.ts";
import { validatePlan } from "../../plans/validate.ts";
import { SQL, START, World } from "../../release/certification/world.ts";
import { evidencePreflight, joinInventory, reviewedEvidence, VERSION_EVIDENCE } from "../../release/evidence.ts";
import type { VersionEvidence } from "../../release/evidence.ts";
import { versionRef } from "../../release/live.ts";
import { ACCOUNT_A, fail, FakeCloud, fakeId, scan, scopeA } from "../C/cloud.ts";
import type { Json as Row } from "../C/cloud.ts";
import { refuses } from "./helpers.ts";
import { stack } from "./stack.ts";

const DATA = { dataRecoveryPlan: digest("data plan") };
const COMMIT = { 1: "a".repeat(40), 2: "b".repeat(40), 3: "c".repeat(40) } as const;
const named = (id: string): string => versionRef({ accountId: ACCOUNT_A, nativeId: "worker-a" }, id);

interface Setup {
  readonly versions?: (rows: Row[]) => Row[];
  readonly serving?: readonly (readonly [string, number])[];
  readonly evidence?: (all: Map<string, VersionEvidence>) => void;
  readonly ledger?: number | null;
  readonly fault?: FakeCloud["fault"];
  readonly age?: number;
  readonly ids?: readonly string[];
  readonly good?: readonly string[];
}

/** Three uploads of Worker A: 1 is old and good, 2 was skipped, 3 serves. */
async function joined(setup: Setup = {}) {
  const world = new World();
  const cloud = new FakeCloud();
  const versions = [3, 2, 1].map((number): Row => ({ id: `ver-${number}`, number, annotations: { "workers/commit_hash": COMMIT[number as 1] } }));
  const settings = (bindings: Row[]): Row[] => bindings;
  cloud.item("accounts.get", ACCOUNT_A, { id: ACCOUNT_A, type: "standard" })
    .item("zones.get", scopeA().accounts[0]!.zones[0]!.id, { id: scopeA().accounts[0]!.zones[0]!.id, name: "demo.example", status: "active", type: "full", account: { id: ACCOUNT_A } })
    .list("workers.list", ACCOUNT_A, ["worker-a", "worker-b"].map((id) => ({ id, tag: fakeId(`t-${id}`), logpush: false, observability: { enabled: true } })))
    .list("workers.settings", ACCOUNT_A, settings([{ type: "d1", name: "DB", database_id: "d1-a" }, { type: "queue", name: "JOBS", queue_name: "queue-a" }]), "worker-a")
    .list("workers.settings", ACCOUNT_A, settings([{ type: "service", name: "API", service: "worker-a" }]), "worker-b")
    .list("workers.versions", ACCOUNT_A, setup.versions?.(versions) ?? versions, "worker-a")
    .list("workers.versions", ACCOUNT_A, [{ id: "ver-b", number: 1 }], "worker-b")
    .list("workers.deployments", ACCOUNT_A, [{ id: "dep-1", strategy: "percentage", created_on: START, versions: (setup.serving ?? [["ver-3", 100]]).map(([version_id, percentage]) => ({ version_id, percentage })) }], "worker-a")
    .list("workers.deployments", ACCOUNT_A, [{ id: "dep-b", strategy: "percentage", created_on: START, versions: [{ version_id: "ver-b", percentage: 100 }] }], "worker-b")
    .list("d1.list", ACCOUNT_A, [{ uuid: "d1-a", name: "db-a", jurisdiction: "eu", read_replication: { mode: "disabled" } }])
    .list("queues.list", ACCOUNT_A, [{ queue_id: fakeId("q-a"), queue_name: "queue-a", settings: { delivery_delay: 0, message_retention_period: 345_600 } }]);
  if (setup.fault !== undefined) cloud.fault = setup.fault;
  const files = world.journals["ref-db"]!.migrations.map((item) => ({ name: item.name, sha256: item.digest }));
  const ledger = setup.ledger === undefined ? 3 : setup.ledger;
  const { snapshot } = await scan({ cloud, storage: { baselines: ledger === null ? {} : { "d1-a": { migrations: files, ledger: files.slice(0, ledger) } } } });
  const bind = (ref: string, kind: string, nativeId: string, label = nativeId): HandleBinding => ({ ref, kind, nativeId, label, profile: "reader", env: "dev", accountId: ACCOUNT_A, zoneId: null });
  const bindings = [bind("ref-a", "worker", "worker-a"), bind("ref-b", "worker", "worker-b"), bind("ref-db", "d1_database", "d1-a", "db-a"), bind("ref-queue", "queue", fakeId("q-a"), "queue-a")];
  const graph = new ResourceGraph(snapshot);
  const known = new Map([1, 2, 3].map((number): [string, VersionEvidence] => [named(`ver-${number}`), {
    contract: VERSION_EVIDENCE, version: named(`ver-${number}`), ref: "ref-a", bundleDigest: digest(`bundle ${number}`), configDigest: digest(`config ${number}`), lifecycleDigest: null,
    bindings: world.bindings("worker-a"), databases: [world.database(3)], origin: named("ver-1"), sourceSha: COMMIT[number as 1], manifestDigest: digest(`manifest ${number}`), plan: digest(`plan ${number}`),
  }]));
  setup.evidence?.(known);
  const inventory = joinInventory({
    graph, scope: scopeA(), bindings, journals: world.journals, now: () => later(START, setup.age ?? 60), maxAgeSeconds: 3600,
    resources: planInventory({ graph, scope: scopeA(), bindings, environment: "dev", manager: () => "connector:demo", revision: () => 1 }),
    versionIds: (ref) => (ref === "ref-a" ? (setup.ids ?? ["ver-1", "ver-2", "ver-3"]) : ["ver-b"]), evidence: (version) => known.get(version) ?? null,
  });
  // The rehearsal world plans and checks against this inventory from here on.
  world.cloud.observe = (ref) => inventory.observe(ref);
  world.cloud.named = (kind, name) => inventory.named(kind, name);
  world.cloud.versions = (ref) => inventory.versions(ref);
  for (const id of setup.good ?? ["ver-1"]) world.knownGood.set(named(id), world.release);
  const check = (change: Partial<ChangeRequest>): string[] =>
    validatePlan(world.plan([change], DATA), inventory, world.policy, world.now, [...world.preflights(), evidencePreflight(inventory)]).blockers.map((item) => item.code);
  const rollback = (id = "ver-1"): string[] => check({ ref: "ref-a", kind: "worker", action: "rollback", desired: { worker: "worker-a", version: named(id) } });
  return { world, inventory, check, rollback };
}

test("a complete scan and complete records allow a rollback plan, and nothing is sent", async () => {
  const { inventory, rollback } = await joined();
  assert.deepEqual(rollback(), []);
  assert.deepEqual(inventory.gaps("ref-a"), []);
  assert.deepEqual(inventory.versions("ref-a").map((item) => item.version), ["ver-3", "ver-2", "ver-1"].map(named));
  assert.deepEqual(inventory.observe("ref-a")!.state, { worker: "worker-a", observability: true, logpush: false, active: [{ version: named("ver-3"), percent: 100 }], lifecycleDigest: null } as Json);
  assert.deepEqual((inventory.observe("ref-db")!.state as JsonObject)["applied"], SQL.slice(0, 3).map((item) => item.path));
  assert.deepEqual(inventory.observe("ref-db")!.dependents, ["ref-a", "ref-b"]);
});

test("a rollback is refused for every missing piece of version evidence", async () => {
  const without = (...ids: string[]) => (all: Map<string, VersionEvidence>): void => ids.forEach((id) => all.delete(named(id)));
  const change = (id: string, more: object) => (all: Map<string, VersionEvidence>): void => void all.set(named(id), { ...all.get(named(id))!, ...more });
  const cases: readonly (readonly [string, Setup, readonly string[]])[] = [
    ["the version in use", { evidence: without("ver-3") }, ["rollback_version_missing", "version_evidence_missing"]],
    ["the version in between", { evidence: without("ver-2") }, ["rollback_version_missing", "version_evidence_missing"]],
    ["the target", { evidence: without("ver-1") }, ["rollback_version_missing", "version_evidence_missing"]],
    ["a record of another Worker", { evidence: change("ver-1", { ref: "ref-b" }) }, ["rollback_version_missing", "version_evidence_missing"]],
    ["a commit that contradicts the provider", { evidence: change("ver-1", { sourceSha: "f".repeat(40) }) }, ["rollback_version_missing", "version_evidence_missing"]],
    ["an upload the host cannot name", { ids: ["ver-1", "ver-3"] }, ["rollback_version_missing", "version_evidence_missing"]],
    ["two versions with one number", { versions: (rows) => rows.map((row) => ({ ...row, number: 1 })) }, ["rollback_version_missing", "version_evidence_missing", "version_order_unknown"]],
    ["a target that nobody found healthy", { good: [] }, ["rollback_version_never_verified"]],
    ["another lifecycle in between", { evidence: change("ver-2", { lifecycleDigest: digest("objects") }) }, ["lifecycle_incompatible"]],
    ["a secret that changed in between", { evidence: change("ver-3", { origin: named("ver-3") }) }, ["secret_changed_since"]],
    ["the target omits its D1 requirement", { evidence: change("ver-1", { databases: [] }) }, ["database_undeclared"]],
    ["the target names a different D1 requirement", { evidence: change("ver-1", { databases: [{ ...new World().database(3), ref: "ref-queue" }] }) }, ["binding_missing", "database_undeclared"]],
    ["a migration history nobody read", { ledger: null }, ["migration_state_unknown"]],
    ["the restored history includes an incompatible migration", { ledger: 5 }, ["schema_incompatible"]],
  ];
  for (const [name, setup, expected] of cases) assert.deepEqual((await joined(setup)).rollback(), expected, name);
});

test("a version older than the target may be unknown, because the way does not lead past it", async () => {
  const { inventory, rollback } = await joined({ versions: (rows) => [...rows, { id: "ver-0", number: 0 }], ids: ["ver-0", "ver-1", "ver-2", "ver-3"] });
  assert.deepEqual(rollback(), []);
  assert.deepEqual(inventory.gaps("ref-a"), ["version_evidence_missing"]);
});

test("traffic on a version that is not listed leaves the state open", async () => {
  const { inventory, check } = await joined({ serving: [["ver-9", 100]] });
  assert.ok(inventory.gaps("ref-a").includes("serving_unknown"));
  assert.equal(Object.hasOwn(inventory.observe("ref-a")!.state as object, "active"), false);
  assert.ok(check({ ref: "ref-queue", kind: "queue", action: "update", desired: { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 0 } }).length === 0, "the queue is not concerned");
});

test("an incomplete read of versions is not a short list", async () => {
  const world = await joined({ fault: ({ operation, path }) => (operation === "workers.versions" && path["script_name"] === "worker-a" ? fail("timeout") : undefined) });
  assert.ok(world.inventory.gaps("ref-a").includes("versions_not_read_in_full"));
  assert.deepEqual(world.inventory.versions("ref-a"), []);
});

test("an old snapshot, and one from the future, is not planned with", async () => {
  for (const age of [3601, -1]) {
    const { inventory } = await joined({ age });
    refuses("inventory_stale", () => inventory.observe("ref-a"));
    refuses("inventory_stale", () => inventory.versions("ref-a"));
    refuses("inventory_stale", () => inventory.named("queue", "queue-a"));
  }
});

test("a setting that the snapshot does not show cannot be changed on a guess", async () => {
  const { check } = await joined();
  assert.deepEqual(check({ ref: "ref-queue", kind: "queue", action: "update", desired: { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 0 } }), []);
  const blind = await joined({ fault: ({ operation }) => (operation === "queues.list" ? { ok: true, result: [{ queue_id: fakeId("q-a"), queue_name: "queue-a", settings: {} }], info: { page: 1, perPage: 100, totalCount: 1 }, bytes: 1 } : undefined) });
  assert.deepEqual(blind.check({ ref: "ref-queue", kind: "queue", action: "update", desired: { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 0 } }), ["state_not_observed"]);
});

test("a reviewed build counts only after a full comparison, and shares its secrets with nothing", () => {
  const about = { version: "ref-version-x", ref: "ref-a", bundleDigest: digest(1), configDigest: digest(2), lifecycleDigest: null, bindings: [], databases: [], sourceSha: COMMIT[1], manifestDigest: digest(3) };
  refuses("version_evidence_missing", () => reviewedEvidence(about, { match: true, complete: false, review: digest(4) }));
  refuses("version_evidence_missing", () => reviewedEvidence(about, { match: false, complete: true, review: digest(4) }));
  assert.equal(reviewedEvidence(about, { match: true, complete: true, review: digest(4) }).origin, "ref-version-x");
});

test("the connector leaves a record of every upload, also of one that was never healthy", async () => {
  const s = stack();
  const old = s.old("worker-a");
  const parts = s.publish(s.releaseOf([10, 100]));
  const approvals = parts.map((part) => s.approve(part));
  await s.deploy(parts[0]!, approvals[0]!);
  assert.equal(await s.book.confirm(parts[0]!.planDigest, { ok: false }), "readback_not_ok");
  const made = s.serves("worker-a").map((item) => versionRef({ ...s.place, nativeId: "worker-a" }, item.version_id)).map((version) => s.book.versionEvidence(version)).filter((item) => item !== null);
  assert.equal(made.length, 1);
  const [record] = made;
  assert.deepEqual([record!.contract, record!.ref, record!.bundleDigest, record!.sourceSha], [VERSION_EVIDENCE, s.refs["worker-a"], s.world.manifest.components[0]!.bundle_sha256, s.world.release.source_sha]);
  assert.equal(record!.origin, old, "its secrets came from the version before it");
  assert.equal(s.book.knownGood().has(record!.version), false);
});

test("what the inventory cannot answer is a refusal with a code, and a setting without a past needs no evidence", async () => {
  const { inventory, check } = await joined();
  refuses("inventory_denied", () => inventory.observe("ref-nobody"));
  refuses("target_missing", () => inventory.versions("ref-nobody"));
  assert.equal(inventory.named("queue", "queue-new"), null);
  // A handle that nobody assigned stands for nothing, not for something new.
  refuses("inventory_denied", () => check({ ref: "ref-new", kind: "kv_namespace", action: "create", desired: { name: "fresh" } }));
  assert.deepEqual(evidencePreflight(inventory)({ kind: "queue", action: "create", expected: null } as never, null as never, inventory, START, null as never), []);
  const gone = await joined({ fault: ({ operation }) => (operation === "workers.list" ? { ok: true, result: [], info: { page: 1, perPage: 100, totalCount: 0 }, bytes: 2 } : undefined) });
  assert.equal(gone.inventory.observe("ref-a"), null);
  refuses("target_missing", () => gone.inventory.versions("ref-a"));
});

test("a version that answered as another release keeps its record, marked as contradicted", async () => {
  const s = stack();
  const parts = s.publish(s.releaseOf([10, 100]));
  const approvals = parts.map((part) => s.approve(part));
  await s.deploy(parts[0]!, approvals[0]!);
  const uploaded = () => s.serves("worker-a").map((item) => versionRef({ ...s.place, nativeId: "worker-a" }, item.version_id))
    .map((version) => s.book.versionEvidence(version)).filter((item) => item !== null);
  assert.equal(uploaded()[0]!.contradicted, undefined);
  assert.equal(await s.book.confirm(parts[0]!.planDigest, { ok: true, release: { source_sha: "f".repeat(40), manifest_digest: digest("other") } }), "version_mismatch");
  assert.equal(uploaded().length, 1, "the way back leads past it");
  assert.equal(uploaded()[0]!.contradicted, true);
});

test("the join hands the contradiction on", async () => {
  const { inventory } = await joined({ evidence: (all) => void all.set(named("ver-3"), { ...all.get(named("ver-3"))!, contradicted: true }) });
  assert.deepEqual(inventory.versions("ref-a").map((item) => item.contradicted), [true, undefined, undefined]);
});
