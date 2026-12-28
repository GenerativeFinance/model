// One case for every remaining rule. Most of them were found by switching off each condition and seeing no test fail.
import assert from "node:assert/strict";
import { test } from "node:test";
import { readJournal, migrationTarget, schemaFit } from "../../changes/state/migrations.ts";
import { propagationSeconds } from "../../changes/protected/edge.ts";
import { bool, canonical, closed, digest, integer, later, list, orNull, redactedDiff, refuseSecrets, sha, text, time } from "../../plans/core.ts";
import type { Json, JsonObject } from "../../plans/core.ts";
import { readWranglerConfig } from "../../plans/imports.ts";
import type { ChangePlan, ChangeRequest } from "../../plans/plan.ts";
import { validatePlan } from "../../plans/validate.ts";
import { checkApproval } from "../../release/approval.ts";
import { PROFILE, SQL, World } from "../../release/certification/world.ts";
import type { Envelope } from "../../release/certification/world.ts";
import { Journal, MemoryStore } from "../../release/journal.ts";
import type { Entry } from "../../release/journal.ts";
import { buildManifest, checkReadback, identityOf, manifestDigest, migrationDigest, treeDigest, verifyManifest } from "../../release/manifest.ts";
import { releasePreflight } from "../../release/preflight.ts";
import { proposeRecovery } from "../../release/recovery.ts";
import { copy, refuses } from "./helpers.ts";

const DATA = { dataRecoveryPlan: digest("data") };
const validate = (world: World, plan: ChangePlan): string[] =>
  [...new Set(validatePlan(plan, world.cloud, world.policy, world.now, world.preflights()).blockers.map((item) => item.code))];

test("closed shapes accept exactly their form", () => {
  const shape = closed({ a: integer(1, 3), b: orNull(bool), c: list(text(/^x+$/, 3), 2, 1) });
  shape({ a: 1, b: null, c: ["x"] }, "v");
  for (const bad of [null, [], "x", {}, { a: 1, b: null }, { a: 0, b: null, c: ["x"] }, { a: 4, b: null, c: ["x"] }, { a: "1", b: null, c: ["x"] }, { a: 1, b: 1, c: ["x"] },
    { a: 1, b: null, c: [] }, { a: 1, b: null, c: ["x", "x", "x"] }, { a: 1, b: null, c: "x" }, { a: 1, b: null, c: ["xxxx"] }, { a: 1, b: null, c: ["y"] }, { a: 1, b: null, c: [["x"]] }, { a: 1, b: null, c: ["x"], d: 1 }]) refuses("invalid", () => shape(bad, "v"));
  refuses("invalid", () => shape(Object.assign(Object.create({ c: ["x"] }), { a: 1, b: null }), "v"));
  refuses("invalid", () => time("2026-02-30T00:00:00Z", "t"));
  refuses("invalid", () => sha(["a".repeat(64)], "s"));
  let deep: Json = 1;
  for (let i = 0; i < 60; i++) deep = [deep];
  refuses("invalid", () => canonical(deep));
});

test("secrets are found in lists and in field names, and a diff names removed fields", () => {
  const secret = "bearer abcdefghijklmnop";
  for (const value of [[secret], { a: [secret] }, { [secret]: 1 }]) refuses("secret_in_input", () => refuseSecrets(value));
  assert.deepEqual(redactedDiff({ a: 1, b: true }, { a: 1, c: ["10.1.2.3", "x"] }), [
    { path: "b", change: "removed", before: true, after: null }, { path: "c", change: "added", before: null, after: ["[redacted]", "x"] }]);
});

// Plans

test("a plan does not end before it begins, and a new resource has no base", () => {
  const world = new World();
  const kv = { kind: "kv_namespace", action: "create", desired: { name: "fresh" } };
  refuses("invalid", () => world.plan([{ ...kv, ref: "ref-new" }], { expiresAt: world.now }));
  refuses("already_exists", () => world.plan([{ ...kv, ref: "ref-new", baseDigest: digest("x") }]));
  refuses("already_exists", () => world.plan([{ ...kv, ref: "ref-kv", baseDigest: null }]));
  refuses("dependency_unknown", () => world.plan([{ ...kv, ref: "ref-new", dependsOn: ["ref-new"] }]));
});

test("validation finds a resource that appeared, moved to another project or environment, or lies in a wrong region", () => {
  const make = (region: string | null, desired: string): Partial<ChangeRequest> => ({ ref: "ref-new", kind: "d1_database", action: "create", region, desired: { name: "db-new", region: desired, readReplication: "disabled" } });
  const world = new World();
  const plan = world.plan([make("eu", "eu")]);
  assert.deepEqual(validate(world, plan), []);
  world.cloud.meddle("ref-new", { ...world.cloud.observe("ref-kv")!, ref: "ref-new", kind: "d1_database", state: { name: "else" } });
  assert.deepEqual(validate(world, plan), ["already_exists"]);
  const clean = new World();
  assert.deepEqual(validate(clean, clean.plan([make("us", "eu")])), ["region_not_allowed"]);
  assert.deepEqual(validate(clean, clean.plan([make(null, "eu")])), ["region_not_allowed"]);
  assert.deepEqual(validate(clean, clean.plan([{ ref: "ref-new", kind: "kv_namespace", action: "create", region: "us", desired: { name: "fresh" } }])), ["region_not_allowed"]);
  const update = clean.plan([{ ref: "ref-kv", kind: "kv_namespace", action: "update", desired: { name: "cache-b" } }]);
  clean.cloud.meddle("ref-kv", { project: "demo-other", revision: 1 });
  assert.deepEqual(validate(clean, update), ["remote_changed", "wrong_project"]);
  clean.cloud.meddle("ref-kv", { project: "demo-gefi", environment: "prod", revision: 1 });
  assert.deepEqual(validate(clean, update), ["remote_changed", "wrong_environment"]);
});

test("a Wrangler binding is complete and has a name of its own", () => {
  const config = (kv: object[]): string => JSON.stringify({ name: "a", kv_namespaces: kv });
  for (const bad of [{ binding: "A" }, { id: "x" }, { binding: "A", id: "" }]) refuses("binding_incomplete", () => readWranglerConfig(config([bad]), null));
  refuses("binding_duplicate", () => readWranglerConfig(config([{ binding: "A", id: "x" }, { binding: "A", id: "y" }]), null));
});

// Releases

/** The blockers for the first component after the plan or the world was edited. */
function release(edit: { more?: JsonObject; plan?: (plan: any) => void; world?: (world: World) => void; context?: object } = {}): string[] {
  const world = new World();
  const more = edit.more ?? {};
  const plan = copy(world.plan(world.releaseOf([10, 100], more)));
  edit.plan?.(plan);
  edit.world?.(world);
  const context = { verified: world.manifest, built: { configs: world.built, target: null }, journals: world.journals, knownGood: new Set<string>(), ...edit.context };
  return [...new Set(releasePreflight(context)(plan.changes[0], plan, world.cloud, world.now, world.policy))];
}
const DB = { name: "DB", type: "d1_database", target: "db-a" };

test("only the verified artifact is deployed", () => {
  assert.deepEqual(release(), []);
  assert.deepEqual(release({ context: { verified: null } }), ["artifact_not_verified"]);
  assert.deepEqual(release({ plan: (plan) => (plan.artifactDigest = null) }), ["artifact_not_verified"]);
  assert.deepEqual(release({ plan: (plan) => (plan.artifactDigest = digest("other")) }), ["artifact_differs"]);
  assert.deepEqual(release({ more: { bundleDigest: digest("other") } }), ["artifact_differs"]);
  assert.deepEqual(release({ more: { configDigest: digest("other") } }), ["artifact_differs"]);
  assert.deepEqual(release({ plan: (plan) => (plan.changes[0].expected.state.worker = "worker-z") }), ["artifact_other_worker"]);
  assert.deepEqual(release({ plan: (plan) => plan.changes.reverse() }), ["release_incomplete_or_reordered"]);
});

test("traffic only rises, ends at 100 and starts from one version", () => {
  for (const traffic of [[10, 50], [50, 50, 100], [50, 10, 100]]) assert.deepEqual(release({ more: { traffic } }), ["traffic_invalid"]);
  const split = [{ version: "ref-version-a1", percent: 60 }, { version: "ref-version-a0", percent: 40 }];
  assert.deepEqual(release({ plan: (plan) => (plan.changes[0].expected.state.active = split) }), ["split_in_progress"]);
  assert.deepEqual(release({ plan: (plan) => (plan.changes[0].expected.state.active = split.slice(0, 1)) }), ["split_in_progress"]);
});

test("a binding points to our own resource in the same environment", () => {
  const db = (change: object) => release({ world: (world) => world.cloud.meddle("ref-queue", change) });
  assert.deepEqual(db({ project: "demo-other" }), ["binding_foreign"]);
  assert.deepEqual(db({ environment: "prod" }), ["binding_other_environment"]);
  assert.deepEqual(release({ more: { bindings: [DB, { name: "ROOM", type: "durable_object", target: "Room" }] }, context: { built: undefined } }), []);
  // worker-b uses worker-a, and both are in the plan. The order must be stated.
  const world = new World();
  const plan = copy(world.plan(world.releaseOf([10, 100])));
  plan.changes[1].dependsOn = [];
  const context = { verified: world.manifest, built: { configs: world.built, target: null }, journals: world.journals, knownGood: new Set<string>() };
  assert.deepEqual(releasePreflight(context)(plan.changes[1], plan, world.cloud, world.now, world.policy), ["dependency_not_listed"]);
});

test("the database a Worker is bound to is declared, known and in the expected state", () => {
  const need = (more: object): JsonObject => ({ databases: [{ ref: "ref-db", position: 3, journalDigest: readJournal(SQL).prefixes[3]!, ...more }] as unknown as Json });
  assert.deepEqual(release({ more: { databases: [] } }), ["database_undeclared"]);
  assert.deepEqual(release({ more: need({ journalDigest: digest("other") }) }), ["migration_digest_mismatch"]);
  assert.deepEqual(release({ more: { bindings: [], ...need({ ref: "ref-kv" }) }, context: { built: undefined } }), ["binding_missing"]);
  assert.deepEqual(release({ more: { bindings: [], ...need({ ref: "ref-gone" }) }, context: { built: undefined } }), ["binding_missing"]);
  assert.deepEqual(release({ context: { journals: {} } }), ["migration_files_missing"]);
  assert.deepEqual(release({ world: (world) => world.cloud.meddle("ref-db", { state: { name: "db-a", region: "eu", readReplication: "disabled", applied: ["0001_init.sql", "0002_other.sql", "0003_author.sql"] } }) }), ["migration_history_diverged"]);
});

test("a rollback goes to another version of the same Worker that is not too old", () => {
  const world = new World();
  const back = (desired: object): string[] => validate(world, world.plan([{ ref: "ref-a", kind: "worker", action: "rollback", desired: { worker: "worker-a", version: "ref-version-a1", ...desired } }], DATA));
  assert.deepEqual(back({}), ["rollback_already_active"]);
  assert.deepEqual(back({ worker: "worker-b" }), ["artifact_other_worker"]);
  const old = world.cloud.versions("ref-a")[0]!;
  const many = [...Array.from({ length: 100 }, (_, index) => ({ ...old, version: `ref-version-n${index}` })), old];
  world.cloud.versions = () => many;
  world.cloud.meddle("ref-a", { state: { ...(world.cloud.observe("ref-a")!.state as JsonObject), active: [{ version: "ref-version-n0", percent: 100 }] } });
  assert.deepEqual(back({}), ["rollback_version_too_old"]);
});

test("a manifest cannot be made from incomplete or foreign parts", () => {
  const world = new World();
  const about = { source_sha: "b".repeat(40), run_id: "42", run_attempt: 1, environment: "dev", wrangler: "0" };
  const sql = { "worker-a/DB": SQL };
  refuses("candidate_sha_invalid", () => buildManifest({ ...about, source_sha: "main" }, world.built, sql, PROFILE));
  refuses("environment_invalid", () => buildManifest({ ...about, environment: "toString" }, world.built, sql, PROFILE));
  refuses("components_invalid", () => buildManifest(about, [...world.built].reverse(), sql, PROFILE));
  refuses("databases_invalid", () => buildManifest(about, world.built, {}, PROFILE));
  refuses("bundle_missing", () => treeDigest([]));
  refuses("bundle_invalid", () => treeDigest([SQL[0]!, SQL[0]!]));
  refuses("migrations_missing", () => migrationDigest([{ path: "readme.txt", bytes: new Uint8Array() }]));
  const manifest = buildManifest(about, world.built, sql, PROFILE);
  const check = (built = world.built, changed: any = manifest) => () => verifyManifest(changed, about, built, sql, PROFILE);
  assert.equal(check()(), manifest.manifest_digest);
  refuses("manifest_digest_mismatch", check(world.built.slice(1)));
  refuses("manifest_digest_mismatch", check(world.built.map((item) => ({ ...item, worker: "worker-z" }))));
  const signed = (body: object): object => ({ ...body, manifest_digest: manifestDigest(body as never) });
  refuses("manifest_invalid", check(world.built, signed({ ...manifest, schema: "other" })));
  refuses("manifest_invalid", check(world.built, signed({ ...manifest, components: {} })));
  refuses("databases_invalid", check(world.built, signed({ ...manifest, d1_migrations: {} })));
});

test("an identity is complete or it is none", () => {
  const release = { source_sha: "a".repeat(40), manifest_digest: "b".repeat(64) };
  assert.deepEqual(identityOf({ ok: true, release }), release);
  for (const bad of [null, 1, { ok: false, release }, { ok: true }, { ok: true, release: null }, { ok: true, release: "x" }, { ok: true, release: { ...release, source_sha: "main" } }, { ok: true, release: { ...release, source_sha: 1 } },
    { ok: true, release: { ...release, manifest_digest: "x" } }, { ok: true, release: { ...release, manifest_digest: 1 } }]) assert.equal(identityOf(bad), null);
  assert.equal(checkReadback({ ok: true, release: { ...release, source_sha: "c".repeat(40) } }, release), "version_mismatch");
});

// State and protected settings

test("the remaining SQL forms have a stated effect", () => {
  const effect = (sql: string): string => readJournal([SQL[0]!, { path: "0002_x.sql", bytes: new TextEncoder().encode(sql) }]).migrations[1]!.effect;
  const cases: Record<string, string> = {
    "PRAGMA defer_foreign_keys = true": "additive", "CREATE VIEW v AS SELECT 1": "additive", "DROP INDEX i": "additive", "DROP VIEW v": "breaking", "DROP TRIGGER t": "breaking",
    "REPLACE INTO notes VALUES (1, 'x')": "data_change", "CREATE UNIQUE INDEX i ON [notes](title)": "tightening", "CREATE UNIQUE INDEX i ON `notes`(title)": "tightening",
    "CREATE TABLE IF NOT EXISTS fresh (id); INSERT INTO fresh VALUES (1)": "additive", "CREATE TABLE main.fresh (id); INSERT INTO main.fresh VALUES (1)": "additive",
    "CREATE TABLE main.fresh (id); INSERT INTO main.notes VALUES (9, 'x')": "data_change",
    "CREATE TABLE \"DROP TABLE notes\" (id)": "additive",
  };
  for (const [sql, wanted] of Object.entries(cases)) assert.equal(effect(sql), wanted, sql);
  refuses("migration_statement_refused", () => effect("INSERT INTO notes SELECT load_extension('x')"));
  refuses("migration_unreadable", () => effect('DROP TABLE "notes'));
});

test("positions outside the journal fit nothing", () => {
  const journal = readJournal(SQL);
  refuses("migration_nothing_pending", () => migrationTarget(journal, 2, 2));
  refuses("migration_nothing_pending", () => migrationTarget(journal, 2, 9));
  assert.deepEqual([schemaFit(journal, 9, 5), schemaFit(journal, 5, 9)], ["schema_incompatible", "schema_incompatible"]);
});

test("a migration that may touch rows needs a data plan, and one that fails in the rehearsal is not run", () => {
  const world = new World();
  const journal = world.journals["ref-db"]!;
  const step = (desired: JsonObject): Partial<ChangeRequest> => ({ ref: "ref-db", kind: "d1_database", action: "migrate", restore: world.restore(3), desired });
  assert.deepEqual(validate(world, world.plan([step(migrationTarget(journal, 3, 4))])), ["data_recovery_plan_missing"]);
  assert.deepEqual(validate(world, world.plan([step(migrationTarget(journal, 3, 4))], DATA)), []);
  const twice = readJournal([...SQL.slice(0, 3), { path: "0004_again.sql", bytes: new TextEncoder().encode("CREATE TABLE tags (id INTEGER);") }]);
  (world.journals as Record<string, unknown>)["ref-db"] = twice;
  assert.deepEqual(validate(world, world.plan([step(migrationTarget(twice, 3, 4))])), ["migration_rehearsal_failed"]);
});

test("a database can be made, a setting changed and a rule added, each read back in full", () => {
  const world = new World();
  const rules = copy(world.cloud.observe("ref-rules")!.state);
  rules.rules.push({ id: "ref-rule-9", manager: "connector:demo", action: "log", expression: 'http.host eq "x.example"', enabled: true });
  for (const change of [
    { ref: "ref-new-db", kind: "d1_database", action: "create", region: "eu", desired: { name: "db-new", region: "eu", readReplication: "disabled" } },
    { ref: "ref-new-db", kind: "d1_database", action: "update", desired: { readReplication: "auto" } },
    { ref: "ref-rules", kind: "ruleset", action: "update", desired: rules },
    { ref: "ref-b", kind: "worker", action: "configure", desired: { observability: false, logpush: false } },
  ]) assert.equal(world.approved([change]).report.reason, "read_back", `${change.kind}.${change.action}`);
  assert.deepEqual((world.cloud.observe("ref-new-db")!.state as JsonObject)["applied"], []);
  assert.equal((world.cloud.observe("ref-rules")!.state as JsonObject)["version"], 8);
});

test("a domain, a route and a secret need a Worker of this project and environment", () => {
  const world = new World();
  const domain = (worker: string): string[] => validate(world, world.plan([{ ref: "ref-domain", kind: "worker_domain", action: "create", desired: { hostname: "x.demo.example", worker } }]));
  assert.deepEqual([domain("worker-b"), domain("worker-z")], [[], ["dependency_missing"]]);
  world.cloud.meddle("ref-b", { project: "demo-other" });
  assert.deepEqual(domain("worker-b"), ["dependency_foreign"]);
  world.cloud.meddle("ref-b", { project: "demo-gefi", environment: "prod" });
  assert.deepEqual(domain("worker-b"), ["dependency_other_environment"]);
  for (const worker of ["ref-kv", "ref-gone"]) {
    assert.deepEqual(validate(world, world.plan([{ ref: "ref-secret", kind: "worker_secret", action: "rotateSecret", desired: { worker, name: "SIGNING_SEED", vaultRef: "ref-v", vaultVersion: 2 } }])), ["dependency_missing", "setting_differs"]);
  }
  assert.equal(propagationSeconds({ kind: "dns_record", expected: null }), 0);
});

test("opening an Access policy to nobody is a lockout even when it was closed before", () => {
  const world = new World();
  world.cloud.meddle("ref-policy", { state: { name: "staff", decision: "deny", include: ["ref-group-staff"], operators: [] } });
  assert.deepEqual(validate(world, world.plan([{ ref: "ref-policy", kind: "access_policy", action: "update", desired: { name: "staff", decision: "allow", include: [], operators: [] } }])), ["policy_lockout"]);
});

test("a clearance from the future does not count", () => {
  const world = new World();
  const retention = world.retention("ref-dns-old", { clearedAt: later(world.now, 60) });
  assert.deepEqual(validate(world, world.plan([{ ref: "ref-dns-old", kind: "dns_record", action: "retire", retention }])), ["retention_clearance_too_old"]);
});

// Approvals, engine and receipts

const KV = { ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } };

test("an approval needs a known cost, an end after its start and a plan that already exists", () => {
  const world = new World();
  const check = (plan: ChangePlan, more: object) => checkApproval(world.approve(plan, more)[0], plan, world.authority, world.now);
  const plan = world.plan([KV]);
  assert.equal(typeof check(plan, {}), "object");
  assert.equal(check(world.plan([{ ...KV, estimate: null }]), {}), "cost_not_approved");
  assert.equal(check(plan, { expiresAt: world.now }), "approval_lives_too_long");
  assert.equal(check(plan, { issuedAt: "2025-12-31T23:59:59Z", expiresAt: "2026-01-01T00:30:00Z" }), "approval_not_yet_valid");
});

test("approvals are kept one by one, and one bad approval does not hide a good one", () => {
  const world = new World();
  const plan = world.plan(world.releaseOf([100]));
  const [a, b] = world.approve(plan) as [Envelope, Envelope];
  const first = world.run(plan, ["nonsense", a]);
  assert.deepEqual([first.waiting, first.missing], ["signature_invalid", ["ref-b"]]);
  const again = world.run(plan, [a]);
  assert.deepEqual([again.waiting, again.receipts, again.missing], ["approval_missing", first.receipts, ["ref-b"]]);
  // The nonce of the first Worker's approval does not work for the second one.
  const { nonce } = a.payload as JsonObject;
  assert.equal(world.run(plan, [world.approveOne(plan, "ref-b", { nonce: nonce! })]).waiting, "approval_already_used");
  const done = world.run(plan, [b]);
  assert.deepEqual([done.state, done.missing], ["verified", []]);
  const approvals = world.journal.read(plan.planDigest).find((item) => item.to === "authorized")!.facts["approvals"] as unknown as { target: string; approvalId: string }[];
  assert.deepEqual(approvals.map((item) => [item.target, item.approvalId]), [["ref-a", "approval-1"], ["ref-b", "approval-2"]]);
});

test("a held approval does not outlive a change of owner", () => {
  const world = new World();
  const plan = world.plan([KV, { ...KV, ref: "ref-new-kv2", desired: { name: "fresh-2" } }]);
  world.run(plan, [world.approveOne(plan, "ref-new-kv")]); // Given while the environment was free.
  world.cloud.unhealthy.set("ref-a", { ok: false });
  const broken = world.approved(world.releaseOf([10, 100]));
  const second = { recovers: broken.plan.planDigest };
  const commands = world.cloud.commands;
  const mixed = world.run(plan, [world.approveOne(plan, "ref-new-kv2", second)]);
  assert.deepEqual([mixed.waiting, mixed.missing, world.cloud.commands], ["release_in_progress", [], commands]);
  assert.equal(world.run(plan, [world.approveOne(plan, "ref-new-kv", second)]).state, "verified");
  // The other way round: the approvals name a job that has given the environment back since.
  const late = new World();
  const waits = late.plan([KV, { ...KV, ref: "ref-new-kv2", desired: { name: "fresh-2" } }]);
  late.journal.append(digest("old"), { at: late.now, from: null, to: "planned", reason: "test", step: null, change: null, facts: {} });
  late.journal.append(digest("old"), { at: late.now, from: "planned", to: "failed", reason: "test", step: null, change: null, facts: {} });
  late.journal.claim("demo-gefi dev acct-a", digest("old"), null);
  const names = { recovers: digest("old") };
  late.run(waits, [late.approveOne(waits, "ref-new-kv", names)]);
  late.journal.release("demo-gefi dev acct-a", digest("old"));
  assert.equal(late.run(waits, [late.approveOne(waits, "ref-new-kv2")]).waiting, "nothing_to_recover");
  assert.equal(late.cloud.commands, 0);
});

test("an approval that ran out after its Worker was finished does not stop the next Worker, but a withdrawal does", () => {
  for (const [end, state, reason] of [["expire", "verified", "read_back"], ["withdraw", "failed", "approval_revoked"]] as const) {
    const world = new World();
    const plan = world.plan(world.releaseOf([100]));
    const envelopes = [world.approveOne(plan, "ref-a", { expiresAt: later(world.now, 60) }), world.approveOne(plan, "ref-b")];
    world.cloud.after.set(3, () => void (end === "expire" ? world.wait(120) : world.authority.revocations.add("approval-1"))); // During the second Worker.
    const report = world.run(plan, envelopes);
    assert.deepEqual([report.state, report.reason], [state, reason], end);
  }
});

test("a halt stops a job in every state in which nothing is on its way", () => {
  for (const [receipts, path] of [[1, ["planned", "halted"]], [2, ["planned", "validated", "halted"]], [3, ["planned", "validated", "awaiting_approval", "halted"]]] as const) {
    const world = new World();
    const plan = world.plan([KV]);
    const store = new MemoryStore();
    const journal = new Journal(store);
    const steps: Entry["to"][] = ["planned", "validated", "awaiting_approval"];
    for (let i = 0; i < receipts; i++) journal.append(plan.planDigest, { at: world.now, from: steps[i - 1] ?? null, to: steps[i]!, reason: "test", step: null, change: null, facts: {} });
    world.journal = journal;
    world.authority.stop = "emergency_halt";
    assert.equal(world.run(plan, world.approve(plan)).reason, "emergency_halt");
    assert.deepEqual(journal.read(plan.planDigest).map((item) => item.to), path);
  }
});

test("a plan that expires while it waits is over, and refusals do not fill the disk", () => {
  const world = new World();
  const plan = world.plan([KV]);
  assert.equal(runTimes(world, plan, 130), 103);
  world.wait(14_400);
  assert.equal(world.run(plan).reason, "plan_expired");
});
function runTimes(world: World, plan: ChangePlan, times: number): number {
  let receipts = 0;
  for (let i = 0; i < times; i++) receipts = world.run(plan, ["nonsense"]).receipts;
  return receipts;
}

test("a readback that differs, and a version with another configuration, end the job", () => {
  const world = new World();
  world.cloud.after.set(1, () => world.cloud.meddle("ref-new-kv", { state: { name: "renamed" } }));
  const { report } = world.approved([KV]);
  assert.deepEqual([report.reason, report.unresolved.length, report.landed.length], ["readback_differs", 1, 1]);
  const other = new World();
  const versions = other.cloud.versions.bind(other.cloud);
  other.cloud.after.set(1, () => (other.cloud.versions = (ref) => versions(ref).map((item, index) => (index === 0 ? { ...item, configDigest: digest("x") } : item))));
  assert.equal(other.approved(other.releaseOf([100])).report.reason, "wrong_artifact");
});

test("a migration that stopped half way is reported with its position, also when the answer was lost", () => {
  for (const answer of ["lost", "given"] as const) {
    const world = new World({ applied: 1 });
    const names = SQL.map((item) => item.path);
    world.cloud.after.set(1, () => world.cloud.meddle("ref-db", { state: { name: "db-a", region: "eu", readReplication: "disabled", applied: names.slice(0, 2) } }));
    if (answer === "lost") world.cloud.faults.set(1, "lost_before");
    const { plan, report } = world.approved([{ ref: "ref-db", kind: "d1_database", action: "migrate", restore: world.restore(1), desired: migrationTarget(world.journals["ref-db"]!, 1, 3) }]);
    assert.equal(report.reason, "migration_partial");
    assert.equal(world.journal.read(plan.planDigest).at(-1)!.facts["applied"], 2);
  }
});

test("a hand-over that was cut short is finished by the same job", () => {
  const world = new World();
  world.cloud.unhealthy.set("ref-a", { ok: false });
  const broken = world.approved(world.releaseOf([10, 100]));
  world.cloud.unhealthy.clear();
  const plan = world.plan(proposeRecovery(broken.plan, broken.report, world.cloud).changes, DATA);
  world.run(plan);
  // The process ended after the environment changed hands and the old job was marked, but before `authorized`.
  assert.ok(world.journal.claim("demo-gefi dev acct-a", plan.planDigest, broken.plan.planDigest));
  world.journal.append(broken.plan.planDigest, { at: world.now, from: "failed", to: "recovering", reason: "recovery_approved", step: null, change: null, facts: { by: plan.planDigest } });
  assert.equal(world.run(plan, world.approve(plan, { recovers: broken.plan.planDigest })).state, "verified");
  assert.equal(world.journal.read(broken.plan.planDigest).at(-1)!.reason, "recovered");
  assert.equal(world.run(plan).state, "verified"); // Asking again changes nothing.
});

test("a job that touched nothing frees the environment for the next one", () => {
  const world = new World();
  world.cloud.faults.set(1, "rejected");
  assert.deepEqual([world.approved([KV]).report.reason, world.journal.holder("demo-gefi dev acct-a")], ["provider_rejected", null]);
  world.wait(1);
  assert.equal(world.approved([KV]).report.state, "verified");
});

test("a journal checks its own lines, not only their digests", () => {
  const job = digest("job");
  const first: Entry = { at: START_AT, from: null, to: "planned", reason: "test", step: null, change: null, facts: {} };
  /** A second receipt that is well formed and has a right digest, but one wrong field. */
  const forged = (more: object): Journal => {
    const store = new MemoryStore();
    const journal = new Journal(store);
    const one = journal.append(job, first);
    const body = { contract: one.contract, integration: one.integration, job, seq: 2, previous: one.digest, ...first, from: "planned", to: "validated", ...more };
    store.putOnce(`jobs/${job}/000002`, canonical({ ...body, digest: digest(body) }));
    return journal;
  };
  assert.equal(forged({}).read(job).length, 2);
  for (const more of [{ seq: 3 }, { job: digest("x") }, { previous: null }, { to: "verified" }, { from: "validated" }]) refuses("journal_damaged", () => forged(more).read(job));
  refuses("journal_key_invalid", () => forged({}).read("../x"));
  refuses("journal_conflict", () => forged({}).append(job, first));
  for (const line of ["null", '{"job":"x"}']) {
    const store = new MemoryStore();
    const journal = new Journal(store);
    assert.ok(journal.claim("s", job, null) && journal.claim("s", job, null) && !journal.claim("s", digest("y"), null));
    store.putOnce(`${ownerFolder(store)}/000002`, line);
    refuses("journal_damaged", () => journal.holder("s"));
  }
  for (const [key, line] of [["000001", "null"], ["000001", '{"job":"x","microusd":-1}'], ["000001", '{"job":"x","microusd":"1"}'], ["000002", '{"job":"x","microusd":1}']] as const) {
    const store = new MemoryStore();
    store.putOnce(`spend/20260101/${key}`, line);
    refuses("journal_damaged", () => new Journal(store).reserve("20260101", job, 1, 10));
  }
});

test("a recovery is proposed only for the job that ended badly, and says what it cannot put back", () => {
  const world = new World();
  const good = world.approved([KV]);
  refuses("recovery_not_needed", () => proposeRecovery(good.plan, good.report, world.cloud));
  world.cloud.faults.set(3, "rejected");
  const bad = world.approved([
    { ref: "ref-kv", kind: "kv_namespace", action: "update", desired: { name: "cache-b" } },
    { ref: "ref-queue", kind: "queue", action: "update", desired: { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 0 } },
  ]);
  refuses("recovery_other_plan", () => proposeRecovery(good.plan, bad.report, world.cloud));
  world.cloud.meddle("ref-kv", null);
  assert.deepEqual(proposeRecovery(bad.plan, bad.report, world.cloud).manual, [{ change: "ref-kv", reason: "resource_gone" }]);
});

test("a release that only uploaded has nothing to put back", () => {
  const world = new World();
  world.cloud.faults.set(2, "rejected");
  const { plan, report } = world.approved(world.releaseOf([10, 100]));
  assert.deepEqual([report.landed.map((item) => item.step), proposeRecovery(plan, report, world.cloud).changes], [["upload"], []]);
});

test("a lifecycle change between two versions blocks the way back, even if it was undone later", () => {
  const world = new World();
  world.approved(world.releaseOf([100]));
  const [now, old] = world.cloud.versions("ref-a") as any[];
  world.cloud.versions = () => [now, { ...old, version: "ref-version-between", lifecycleDigest: digest("class") }, old];
  assert.deepEqual(validate(world, world.plan([{ ref: "ref-a", kind: "worker", action: "rollback", desired: { worker: "worker-a", version: "ref-version-a1" } }], DATA)), ["lifecycle_incompatible"]);
});

const START_AT = "2026-01-01T00:00:00Z";
const ownerFolder = (store: MemoryStore): string => `claims/${store.list("claims")[0]!.split("/")[0]}`;
