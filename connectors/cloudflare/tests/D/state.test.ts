import assert from "node:assert/strict";
import { test } from "node:test";
import { migrationPreflight, migrationTarget, readJournal, reconcileHistory, rehearse, schemaFit } from "../../changes/state/migrations.ts";
import type { MigrationJournal } from "../../changes/state/migrations.ts";
import { digest, later } from "../../plans/core.ts";
import type { ChangeRequest } from "../../plans/plan.ts";
import { SQL, World } from "../../release/certification/world.ts";
import { validatePlan } from "../../plans/validate.ts";
import { refuses } from "./helpers.ts";

const journal = (...sql: string[]): MigrationJournal =>
  readJournal(sql.map((value, index) => ({ path: `${String(index + 1).padStart(4, "0")}_step.sql`, bytes: new TextEncoder().encode(value) })));
const effect = (sql: string): string => journal("CREATE TABLE old (id INTEGER, a TEXT); CREATE TABLE other (id INTEGER);", sql).migrations[1]!.effect;
const blockers = (world: World, change: Partial<ChangeRequest>, more = {}): string[] =>
  validatePlan(world.plan([change], more), world.cloud, world.policy, world.now, world.preflights()).blockers.map((item) => item.code);

test("each statement gets the effect it has on code that is already running", () => {
  const cases: Record<string, string> = {
    "CREATE TABLE fresh (id INTEGER)": "additive",
    "CREATE TABLE fresh (id INTEGER); CREATE UNIQUE INDEX i ON fresh(id); INSERT INTO fresh VALUES (1)": "additive",
    "CREATE UNIQUE INDEX i ON old(a)": "tightening",
    "CREATE TABLE IF NOT EXISTS old (id INTEGER); CREATE UNIQUE INDEX i ON old(a)": "tightening",
    "CREATE TRIGGER t BEFORE INSERT ON old BEGIN SELECT CASE WHEN 1 THEN 1 END; END": "tightening",
    "ALTER TABLE old ADD COLUMN b TEXT": "additive",
    "ALTER TABLE old ADD COLUMN b TEXT NOT NULL DEFAULT ''": "additive",
    "ALTER TABLE old RENAME TO newer": "breaking",
    "ALTER TABLE old DROP COLUMN a": "destructive",
    "UPDATE old SET a = 'DROP TABLE old'": "data_change",
    "INSERT INTO old VALUES (1, 'x')": "data_change",
    "DELETE FROM old": "destructive",
    "-- harmless\nDROP TABLE \"old\"": "destructive",
    "/* DROP TABLE old; */ CREATE INDEX i ON old(a)": "additive",
  };
  for (const [sql, wanted] of Object.entries(cases)) assert.equal(effect(sql), wanted, sql);
});

test("statements without a place in a migration are refused, never guessed", () => {
  for (const sql of ["SELECT 1", "ATTACH 'x' AS y", "PRAGMA writable_schema = 1", "VACUUM", "BEGIN; DROP TABLE old; COMMIT", "CREATE TEMP TABLE x (id)", "WITH x AS (SELECT 1) DELETE FROM old"]) refuses("migration_statement_refused", () => effect(sql));
  refuses("migration_statement_unknown", () => effect("GRANT ALL"));
  for (const sql of ["UPDATE old SET a = 'x", "/* DROP", "CREATE TRIGGER t BEFORE INSERT ON old BEGIN SELECT 1;"]) refuses("migration_unreadable", () => effect(sql));
  refuses("migration_empty", () => effect("-- nothing"));
});

test("a journal has no gaps, and its digest names exact bytes in order", () => {
  refuses("migration_order_broken", () => readJournal([SQL[0]!, SQL[2]!]));
  refuses("migration_name_invalid", () => readJournal([{ path: "init.sql", bytes: SQL[0]!.bytes }]));
  const all = readJournal(SQL);
  assert.equal(readJournal([...SQL].reverse()).digest, all.digest);
  assert.notEqual(journal("CREATE TABLE a (id)").digest, journal("CREATE TABLE a (id) ").digest);
  assert.equal(all.prefixes.at(-1), all.digest);
});

test("schema positions are compared in both directions", () => {
  const all = readJournal(SQL); // additive, additive, additive, tightening, destructive
  assert.equal(schemaFit(all, 1, 3), "fits");
  assert.equal(schemaFit(all, 3, 2), "schema_behind");
  assert.equal(schemaFit(all, 3, 4), "schema_incompatible");
  assert.equal(schemaFit(all, 6, 6), "schema_incompatible");
});

test("an interrupted run is reconciled from its history alone", () => {
  const all = readJournal(SQL);
  const names = SQL.map((item) => item.path);
  const status = (applied: string[]): string => reconcileHistory(applied, all, 1, 3).status;
  assert.deepEqual([1, 2, 3].map((count) => status(names.slice(0, count))), ["none", "partial", "complete"]);
  assert.deepEqual([names.slice(0, 4), [], [names[0]!, names[2]!], ["0001_other.sql", names[1]!]].map(status), ["diverged", "diverged", "diverged", "diverged"]);
  assert.deepEqual(reconcileHistory(names.slice(0, 2), all, 1, 3).remaining, [names[2]]);
});

test("a rehearsal is repeatable and reports the file that fails", () => {
  const all = readJournal(SQL);
  assert.deepEqual(rehearse(all), rehearse(all));
  assert.equal(rehearse(all).reached, 5);
  assert.deepEqual([rehearse(journal("CREATE TABLE a (id)", "CREATE TABLE a (id)")).failedAt, rehearse(journal("CREATE TABLE a (id)", "CREATE TABLE a (id)")).reached], ["0002_step.sql", 1]);
});

function migration(world: World, more: Partial<ChangeRequest> = {}, desired = {}): Partial<ChangeRequest> {
  const all = world.journals["ref-db"]!;
  return {
    ref: "ref-db", kind: "d1_database", action: "migrate", restore: world.restore(2),
    desired: { from: 2, to: 3, journalDigest: all.prefixes[3]!, pending: [{ name: all.migrations[2]!.name, digest: all.migrations[2]!.digest }], ...desired }, ...more,
  };
}

test("a migration needs a tested restore of exactly the state it starts from", () => {
  const world = new World({ applied: 2 });
  assert.deepEqual(blockers(world, migration(world)), []);
  assert.deepEqual(blockers(world, migration(world, { restore: null })), ["restore_not_tested"]);
  assert.deepEqual(blockers(world, migration(world, { restore: world.restore(1) })), ["restore_of_other_state"]);
  assert.deepEqual(blockers(world, migration(world, { restore: world.restore(2, {}, "ref-db-us") })), ["restore_of_other_state"]);
  assert.deepEqual(blockers(world, migration(world, { restore: world.restore(2, { restoredDigest: digest("less") }) })), ["restore_incomplete"]);
  assert.deepEqual(blockers(world, migration(world, { restore: world.restore(2, { testedAt: "2025-12-01T00:00:00Z" }) })), ["restore_test_too_old"]);
  assert.deepEqual(blockers(world, migration(world, { restore: world.restore(2, { testedAt: later(world.now, 60) }) })), ["restore_test_too_old"]);
  assert.equal(world.plan([migration(world)]).approval.capability, "H");
});

test("a migration names exact files and starts at the present position", () => {
  const world = new World({ applied: 2 });
  assert.deepEqual(blockers(world, migration(world, {}, { pending: [{ name: "0003_author.sql", digest: digest("other") }] })), ["migration_digest_mismatch"]);
  assert.deepEqual(blockers(world, migration(world, {}, { journalDigest: digest("other") })), ["migration_digest_mismatch"]);
  const ahead = new World({ applied: 3 });
  assert.deepEqual(blockers(ahead, migration(ahead, { restore: ahead.restore(3) })), ["migration_already_started"]);
  const plan = world.plan([migration(world)]);
  assert.deepEqual(migrationPreflight({})(plan.changes[0]!, plan, world.cloud, world.now, world.policy), ["migration_files_missing"]);
});

test("a bucket cannot be made public, and a queue consumer cannot loop or double", () => {
  const world = new World();
  const bucket = { name: "files", region: "eu", storageClass: "Standard", publicAccess: true };
  refuses("invalid", () => world.plan([{ ref: "ref-bucket", kind: "r2_bucket", action: "create", region: "eu", desired: bucket }]));
  const consumer = (desired: object): Partial<ChangeRequest> => ({ ref: "ref-consumer", kind: "queue_consumer", action: "create", desired: { queue: "ref-queue", worker: "ref-a", deadLetterQueue: null, maxRetries: 1, maxBatchSize: 1, ...desired } });
  assert.deepEqual(blockers(world, consumer({})), []);
  assert.deepEqual(blockers(world, consumer({ deadLetterQueue: "ref-queue" })), ["dead_letter_loop"]);
  assert.deepEqual(blockers(world, consumer({ worker: "ref-foreign" })), ["dependency_foreign"]);
  assert.deepEqual(blockers(world, consumer({ worker: "ref-kv" })), ["dependency_missing"]);
  world.approved([consumer({})]);
  assert.deepEqual(blockers(world, { ...consumer({}), ref: "ref-consumer-2" }), ["consumer_exists"]);
});

test("a removal needs a clearance that somebody else gave for this target", () => {
  const world = new World();
  const removal = (more: Partial<NonNullable<ChangeRequest["retention"]>>): string[] =>
    blockers(world, { ref: "ref-dns-old", kind: "dns_record", action: "retire", retention: world.retention("ref-dns-old", more) });
  assert.deepEqual(removal({}), []);
  assert.deepEqual(removal({ target: "ref-dns" }), ["retention_of_other_target"]);
  assert.deepEqual(removal({ clearedBy: "planner" }), ["retention_self_cleared"]);
  assert.deepEqual(removal({ holdUntil: "2026-06-01T00:00:00Z" }), ["retention_hold"]);
  assert.deepEqual(removal({ clearedAt: "2025-01-01T00:00:00Z" }), ["retention_clearance_too_old"]);
});

test("a shorter retention deletes messages, so it needs a plan for the data, and a queue in use keeps its name", () => {
  const world = new World();
  const queue = (desired: object, more = {}) => {
    const plan = world.plan([{ ref: "ref-queue", kind: "queue", action: "update", desired: { name: "queue-a", retentionSeconds: 345_600, deliveryDelaySeconds: 0, ...desired } }], more);
    return [plan.risk, ...validatePlan(plan, world.cloud, world.policy, world.now, world.preflights()).blockers.map((item) => item.code)];
  };
  assert.deepEqual(queue({ retentionSeconds: 604_800 }), ["low"]);
  assert.deepEqual(queue({ retentionSeconds: 345_599 }), ["critical", "data_recovery_plan_missing"]);
  assert.deepEqual(queue({ retentionSeconds: 60 }, { dataRecoveryPlan: digest("accepted loss") }), ["critical"]);
  assert.deepEqual(queue({ name: "queue-b" }), ["low", "still_in_use"]);
});

test("a migration waits until the code that serves is one, known, and does not need what it removes", () => {
  const world = new World({ applied: 4 });
  const drop = (): string[] => {
    const change = { ref: "ref-db", kind: "d1_database", action: "migrate", restore: world.restore(4), desired: migrationTarget(world.journals["ref-db"]!, 4) };
    return validatePlan(world.plan([change], { dataRecoveryPlan: digest("data") }), world.cloud, world.policy, world.now, world.preflights()).blockers.map((item) => item.code);
  };
  assert.deepEqual(drop(), ["running_code_incompatible"]);
  const [old] = world.cloud.versions("ref-a");
  const serve = (...versions: { version: string; databases: unknown }[]) => {
    world.cloud.versions = () => versions as never;
    world.cloud.meddle("ref-a", { state: { ...(world.cloud.observe("ref-a")!.state as object), active: versions.map((item) => ({ version: item.version, percent: 100 / versions.length })) } as never });
  };
  // It binds the database and names no position, so nobody knows what it needs.
  serve({ ...old!, databases: [] });
  assert.deepEqual(drop(), ["version_evidence_missing"]);
  const apart = { databases: [], bindings: old!.bindings.filter((item) => item.type !== "d1_database") };
  serve({ ...old!, ...apart });
  assert.deepEqual(drop(), []);
  // The running version answered as another release, so its record proves nothing.
  serve({ ...old!, ...apart, contradicted: true } as never);
  assert.deepEqual(drop(), ["version_evidence_missing"]);
  serve({ ...old!, ...apart });
  // Something else that uses the database has no versions, and none are asked for.
  const users = world.cloud.observe("ref-db")!.dependents;
  world.cloud.meddle("ref-db", { dependents: [...users, "ref-queue"] });
  const asked: string[] = [];
  const known = world.cloud.versions;
  world.cloud.versions = (ref) => (asked.push(ref), known(ref));
  assert.deepEqual(drop(), []);
  assert.equal(asked.includes("ref-queue"), false);
  serve({ ...old!, ...apart }, { ...old!, version: "ref-version-a2", ...apart });
  assert.deepEqual(drop(), ["split_in_progress"]);
  world.cloud.versions = () => [];
  assert.deepEqual(drop(), ["version_evidence_missing"]);
});
