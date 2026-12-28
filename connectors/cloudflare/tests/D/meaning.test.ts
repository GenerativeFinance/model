// What an audit of 27 December 2026 found in how SQL, configurations and bindings are read. integration: mock
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { migrationPreflight, migrationTarget, readJournal, schemaFit } from "../../changes/state/migrations.ts";
import { Refusal, canonical, sha256 } from "../../plans/core.ts";
import { importTerraform, readWranglerConfig } from "../../plans/imports.ts";
import { PROFILE, SQL, World } from "../../release/certification/world.ts";
import { composeRelease } from "../../release/compose.ts";
import { releasePreflight } from "../../release/preflight.ts";
import { uploadBody } from "../../release/upload.ts";

const FIRST = "CREATE TABLE notes (id INTEGER PRIMARY KEY, title TEXT);\n";
const CASES: Record<string, string> = {
  "a trigger on a new table that deletes from an old one": "CREATE TABLE wipe (id INTEGER); CREATE TRIGGER t AFTER INSERT ON wipe BEGIN DELETE FROM notes; END; INSERT INTO wipe VALUES (1);",
  "a DROP TABLE behind a table called trigger with a column called begin": "CREATE TABLE trigger (begin INTEGER); DROP TABLE notes; CREATE TABLE other (end INTEGER);",
  "an old table named as a string": "CREATE TABLE IF NOT EXISTS 'notes' (id INTEGER PRIMARY KEY, title TEXT); INSERT OR REPLACE INTO 'notes' SELECT id, 'gone' FROM notes;",
};

const text = (sql: string) => new TextEncoder().encode(sql);
const rows = (db: DatabaseSync): string => {
  try { return JSON.stringify(db.prepare("SELECT title FROM notes ORDER BY id").all().map((r) => r["title"])); } catch { return "no such table"; }
};
for (const [name, sql] of Object.entries(CASES)) test(`rows are lost, so it is not additive: ${name}`, () => {
  const db = new DatabaseSync(":memory:");
  db.exec(FIRST);
  db.exec("INSERT INTO notes VALUES (1,'one'),(2,'two')");
  db.exec(sql);
  const after = rows(db);
  assert.notEqual(after, '["one","two"]', "the case has to lose something");
  let effect: string;
  let fit = "";
  let blockers: readonly string[] = [];
  try {
    const journal = readJournal([{ path: "0001_a.sql", bytes: text(FIRST) }, { path: "0002_b.sql", bytes: text(sql) }]);
    effect = journal.migrations[1]!.effect;
    fit = schemaFit(journal, 1, 2);
    const w = new World({ applied: 2 });
    w.cloud.meddle("ref-db", { state: { name: "db-a", region: "eu", readReplication: "disabled", applied: ["0001_a.sql"] } });
    const versions = w.cloud.versions("ref-a").map((v) => ({ ...v, databases: [{ ref: "ref-db", position: 1, journalDigest: journal.prefixes[1]! }] }));
    w.cloud.versions = () => versions;
    const plan = w.plan([{ ref: "ref-db", kind: "d1_database", action: "migrate", restore: w.restore(1), desired: migrationTarget(journal, 1) }]);
    blockers = migrationPreflight({ "ref-db": journal })(plan.changes[0]!, plan, w.cloud, w.now, w.policy);
  } catch (error) {
    if (!(error instanceof Refusal)) throw error;
    return; // Refusing it is fine.
  }
  assert.ok(effect !== "additive" && fit !== "fits" && blockers.length > 0, `rows after: ${after}; effect ${effect}; old code ${fit}; blockers ${JSON.stringify(blockers)}`);
});

test("a renamed table that already holds rows is not a fresh one", () => {
  const j = readJournal([
    { path: "0001_a.sql", bytes: text(FIRST) }, { path: "0002_b.sql", bytes: text("ALTER TABLE notes RENAME TO memos;") },
    { path: "0003_c.sql", bytes: text("CREATE TABLE IF NOT EXISTS memos (id INTEGER PRIMARY KEY, title TEXT); INSERT OR REPLACE INTO memos SELECT id, 'gone' FROM memos;") }]);
  assert.notEqual(j.migrations[2]!.effect, "additive");
});

test("deleting a Worker that owns Durable Objects needs the same proof as deleting a database", () => {
  const w = new World({ seedLifecycle: "d".repeat(64) });
  const plan = w.plan([{ ref: "ref-b", kind: "worker", action: "retire", retention: w.retention("ref-b") }]);
  const report = w.run(plan, w.approve(plan));
  assert.equal((plan.changes[0]!.expected!.state as any).lifecycleDigest, "d".repeat(64));
  assert.deepEqual([report.state, w.cloud.observe("ref-b") !== null], ["failed", true], `state ${report.state}, reason ${report.reason}, dataRecoveryPlan ${plan.recovery.dataRecoveryPlan}, restore ${plan.changes[0]!.restore}`);
});

test("a drop is refused while the inventory lists a user of the database that nobody can observe", () => {
  const w = new World({ applied: 4 });
  w.cloud.meddle("ref-db", { dependents: ["ref-nobody"] });
  const files = w.journals["ref-db"]!;
  const plan = w.plan([{ ref: "ref-db", kind: "d1_database", action: "migrate", restore: w.restore(4), desired: migrationTarget(files, 4) }], { dataRecoveryPlan: "d".repeat(64) });
  assert.equal(w.cloud.observe("ref-nobody"), null);
  assert.notDeepEqual(migrationPreflight({ "ref-db": files })(plan.changes[0]!, plan, w.cloud, w.now, w.policy), []);
});

const BASE = {
  name: "worker-a", main: "src/index.ts", compatibility_date: "2025-12-01", logpush: false, observability: { enabled: true },
  d1_databases: [{ binding: "DB", database_name: "db-a", database_id: "id-one" }], services: [{ binding: "API", service: "worker-b" }],
  durable_objects: { bindings: [{ name: "ROOM", class_name: "Room" }] }, r2_buckets: [{ binding: "FILES", bucket_name: "files" }],
  queues: { producers: [{ binding: "JOBS", queue: "queue-a" }] },
};
const EDITS: Record<string, (c: any) => void> = {
  "the database ID behind the same name": (c) => { c.d1_databases[0].database_id = "id-two"; },
  "the Worker that owns the Durable Object class": (c) => { c.durable_objects.bindings[0].script_name = "worker-other"; },
  "the jurisdiction of a bucket": (c) => { c.r2_buckets[0].jurisdiction = "eu"; },
  "the entrypoint of a service": (c) => { c.services[0].entrypoint = "Admin"; },
  "a queue consumer": (c) => { c.queues.consumers = [{ queue: "queue-a", max_retries: 0 }]; },
  "how much is logged": (c) => { c.observability = { enabled: true, head_sampling_rate: 0.1 }; },
  "whether anything is logged": (c) => { c.observability = { enabled: false }; },
  "log push switched on": (c) => { c.logpush = true; },
};
for (const [name, edit] of Object.entries(EDITS)) test(`a build that changes ${name} is refused or seen`, () => {
  const files = (c: object) => ({ component: "api", worker: "worker-a", config: new TextEncoder().encode(JSON.stringify(c)), bundle: [{ path: "index.js", bytes: new Uint8Array([1]) }] });
  const sent = (c: object): string => {
    const config = readWranglerConfig(JSON.stringify(c), null);
    return canonical([config, uploadBody(files(c), null, config.bindings as never, { observability: true, logpush: false })]);
  };
  const other = structuredClone(BASE);
  edit(other);
  const before = sent(BASE);
  let after: string;
  try { after = sent(other); } catch { return; }
  assert.notEqual(after, before, "the reader and the upload are the same for both, and nothing was refused");
});

test("a Terraform update that removes a field is not read as an update of something else", () => {
  const plan = (after: object) => importTerraform({ format_version: "1.2", complete: true, resource_changes: [{ address: "db", type: "cloudflare_d1_database", provider_name: "registry.terraform.io/cloudflare/cloudflare", change: { actions: ["update"], before: { account_id: "x", name: "db-a", jurisdiction: "eu" }, after } }] },
    { accountDigest: sha256("x"), zoneDigests: [], refs: { db: "ref-db" } });
  assert.throws(() => plan({ account_id: "x", name: "db-b", jurisdiction: "eu" }), /hidden_replacement/);
  assert.throws(() => plan({ account_id: "x", name: "db-a" }), /hidden_replacement/, JSON.stringify((() => { try { return plan({ account_id: "x", name: "db-a" }).changes; } catch { return null; } })()));
});

test("a deploy whose bindings are not those of the verified configuration is refused", () => {
  const seen: string[] = [];
  const cases: Record<string, (w: World) => any> = {
    "bindings and databases left out": () => ({ bindings: [], databases: [] }),
    "the queue is another one": (w) => {
      const queue = w.cloud.observe("ref-queue")!;
      w.cloud.meddle("ref-queue-b", { ...queue, ref: "ref-queue-b", dependents: [], state: { name: "queue-b", retentionSeconds: 60, deliveryDelaySeconds: 0 } });
      return { bindings: w.bindings("worker-a").map((b) => (b.name === "JOBS" ? { ...b, target: "queue-b" } : b)) };
    },
  };
  for (const [name, more] of Object.entries(cases)) {
    const w = new World(); // The verified configuration binds DB to db-a and JOBS to queue-a.
    const { plan, report } = w.approved(w.releaseOf([100], more(w)));
    if (report.state === "verified") seen.push(`${name}: ${report.state}, risk ${plan.risk}, reasons ${plan.changes[0]!.reasons}, diff ${JSON.stringify(plan.changes[0]!.diff.filter((d) => d.path === "bindings").map((d) => [d.change, d.before]))}`);
  }
  assert.deepEqual(seen, []);
});

const second = (sql: string, first = FIRST): string => {
  try {
    return readJournal([{ path: "0001_a.sql", bytes: text(first) }, { path: "0002_b.sql", bytes: text(sql) }]).migrations[1]!.effect;
  } catch (error) {
    assert.ok(error instanceof Refusal, String(error));
    return error.code;
  }
};
const TRIGGER = (body: string, head = "t AFTER INSERT ON fresh") => `CREATE TABLE fresh (id INTEGER); CREATE TRIGGER ${head} BEGIN ${body} END;`;

test("each kind of statement keeps its meaning, wherever its words are used as names", () => {
  const cases: readonly (readonly [string, string])[] = [
    // A trigger does what its body does.
    [TRIGGER("SELECT RAISE(ABORT, 'no');"), "additive"],
    [TRIGGER("INSERT INTO fresh VALUES (1);"), "additive"],
    [TRIGGER("INSERT INTO notes VALUES (1, 'x');"), "data_change"],
    [TRIGGER("UPDATE notes SET title = CASE WHEN id = 1 THEN 'a' ELSE 'b' END;"), "data_change"],
    [TRIGGER("SELECT 1; DELETE FROM notes;"), "destructive"],
    ["CREATE TRIGGER t AFTER INSERT ON notes BEGIN SELECT 1; END;", "tightening"],
    ["CREATE TRIGGER t AFTER INSERT ON notes BEGIN DELETE FROM notes; END;", "destructive"],
    // Names that look like the edges of a trigger.
    [TRIGGER("DELETE FROM notes;", "end AFTER INSERT ON fresh"), "migration_unreadable"],
    [TRIGGER("DELETE FROM notes;", "t AFTER UPDATE OF begin ON fresh"), "migration_unreadable"],
    [TRIGGER("SELECT 1;", "begin AFTER INSERT ON fresh") + " DROP TABLE notes; CREATE TABLE more (end INTEGER);", "refused"],
    [TRIGGER("SELECT 1;", "t AFTER UPDATE OF begin ON fresh") + " DROP TABLE notes; CREATE TRIGGER end AFTER INSERT ON fresh BEGIN SELECT 1; END", "refused"],
    ["CREATE TRIGGER t AFTER INSERT ON notes BEGIN SELECT end; DELETE FROM notes; END;", "migration_unreadable"],
    ["CREATE TABLE begin (x); DROP TABLE notes; CREATE TABLE more (end);", "destructive"],
    // The verb of ALTER is the word after the table.
    ["ALTER TABLE rename DROP COLUMN title;", "destructive"],
    ["ALTER TABLE main.notes DROP COLUMN title;", "destructive"],
    ["ALTER TABLE notes RENAME COLUMN title TO heading;", "breaking"],
    ["ALTER TABLE notes ADD COLUMN extra TEXT;", "additive"],
    // Names.
    ["CREATE TABLE 'x' (id INTEGER);", "migration_statement_unknown"],
    ["INSERT INTO 'notes' VALUES (1, 'x');", "migration_statement_unknown"],
    ["CREATE TABLE temp.x (id INTEGER);", "migration_statement_refused"],
    ["CREATE TABLE \"Notes\" (id INTEGER); INSERT INTO notes VALUES (1, 'x');", "data_change"],
    ["CREATE TABLE fresh (id INTEGER); ALTER TABLE fresh RENAME TO newer; INSERT INTO newer VALUES (1);", "breaking"],
    ["CREATE TABLE \u00e9t\u00e9 (id INTEGER);", "migration_unreadable"],
    ["CREATE TABLE \"\u00e9t\u00e9\" (id INTEGER); -- caf\u00e9", "additive"],
    ["CREATE TABLE x (id INTEGER);\u0000 DROP TABLE notes;", "migration_unreadable"],
  ];
  assert.deepEqual(cases.map(([sql, wanted]) => [sql, wanted === "refused" && second(sql).startsWith("migration_") ? wanted : second(sql)]), cases);
  const swapped = readJournal([{ path: "0001_a.sql", bytes: text(FIRST) }, { path: "0002_b.sql", bytes: text("CREATE TABLE x (id); DROP TABLE x; ALTER TABLE notes RENAME TO x; INSERT INTO x VALUES (1);") }]);
  assert.deepEqual(swapped.migrations[1]!.statements.map((item) => item.effect), ["additive", "destructive", "breaking", "data_change"]);
});

test("what the reader calls additive leaves every row of an older table as it was", () => {
  // Every sequence of two of these statements, on real SQLite. The reader may be too careful. It may not be too trusting.
  const parts = [
    "CREATE TABLE fresh (id INTEGER PRIMARY KEY, title TEXT);", "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, title TEXT);", "INSERT OR REPLACE INTO notes SELECT id, 'gone' FROM notes;",
    "ALTER TABLE notes RENAME TO fresh;", "ALTER TABLE notes RENAME TO other;", "ALTER TABLE fresh RENAME TO notes;", "INSERT OR REPLACE INTO fresh SELECT id, 'gone' FROM fresh;", "DROP TABLE IF EXISTS notes;", "DROP TABLE IF EXISTS fresh;",
    "CREATE TRIGGER t AFTER INSERT ON fresh BEGIN DELETE FROM notes; END;", "CREATE TRIGGER t2 AFTER INSERT ON fresh BEGIN UPDATE notes SET title = 'gone'; END;", "INSERT INTO fresh VALUES (9, 'new');", "ALTER TABLE notes ADD COLUMN extra TEXT;", "CREATE UNIQUE INDEX i ON notes(title);",
  ];
  let [ran, additive, lost] = [0, 0, 0];
  for (const a of parts) for (const b of parts) for (const c of parts) {
    const sql = [a, b, c].join("\n");
    const db = new DatabaseSync(":memory:");
    db.exec(FIRST + "INSERT INTO notes VALUES (1,'one'),(2,'two');");
    try { db.exec(sql); } catch { db.close(); continue; }
    ran++;
    const kept = rows(db).startsWith('["one","two"');
    db.close();
    const effect = second(sql);
    if (!kept) lost++;
    if (effect === "additive") { additive++; assert.ok(kept, sql); }
  }
  assert.ok(ran > 500 && additive > 20 && lost > 200, `${ran} ran, ${additive} additive, ${lost} lost rows`);
});

test("a Worker without objects can still be removed, and one with objects can be with a tested copy", () => {
  for (const [lifecycle, more, state] of [[null, {}, "verified"], ["d".repeat(64), { restore: true }, "verified"], ["d".repeat(64), {}, "failed"]] as const) {
    const w = new World({ seedLifecycle: lifecycle });
    const proof = "restore" in more ? { restore: w.restore(0, {}, "ref-b") } : {};
    const plan = w.plan([{ ref: "ref-b", kind: "worker", action: "retire", retention: w.retention("ref-b"), ...proof }], "restore" in more ? { dataRecoveryPlan: "e".repeat(64) } : {});
    assert.equal(w.run(plan, w.approve(plan)).state, state);
  }
});

test("a configuration that carries the ID of another database is refused where the host knows the ID", () => {
  const w = new World();
  const journal = w.journals["ref-db"]!;
  const compose = (id?: string) => composeRelease({
    manifest: w.manifest, expected: w.manifest as never, built: w.built, migrations: { "worker-a/DB": SQL }, profile: PROFILE, target: null,
    refs: { "worker-a": "ref-a", "worker-b": "ref-b" }, databases: { "db-a": { ref: "ref-db", journal, ...(id === undefined ? {} : { id }) } }, traffic: [100],
  });
  assert.equal(compose("synthetic").length, 2);
  assert.equal(compose().length, 2);
  assert.throws(() => compose("another"), (error) => error instanceof Refusal && error.code === "binding_differs");
});

test("a part of a configuration that a version cannot carry is named, not dropped", () => {
  const code = (edit: (c: any) => void, now = { observability: true, logpush: false }): string | null => {
    const c = structuredClone(BASE);
    edit(c);
    try {
      const files = { component: "api", worker: "worker-a", config: text(JSON.stringify(c)), bundle: [{ path: "index.js", bytes: new Uint8Array([1]) }] };
      uploadBody(files, null, readWranglerConfig(JSON.stringify(c), null).bindings as never, now);
      return null;
    } catch (error) {
      return error instanceof Refusal ? error.code : String(error);
    }
  };
  const same = (): void => undefined;
  assert.deepEqual([code(same), code((c) => { delete c.observability; delete c.logpush; }), code(same, { observability: false, logpush: false }), code(same, { observability: true, logpush: true })],
    [null, null, "upload_setting_unsupported", "upload_setting_unsupported"]);
  assert.equal(code((c) => { c.queues.consumers = [{ queue: "queue-a" }]; }), "upload_setting_unsupported");
  assert.equal(code((c) => { c.queues.other = []; }), "config_unsupported");
  assert.equal(code((c) => { c.durable_objects.other = []; }), "config_unsupported");
});

test("a plan is compared with the very configuration that the manifest covers", () => {
  const w = new World();
  const plan = w.plan(w.releaseOf([100]));
  const codes = (edit: { configs?: readonly any[]; desired?: object }): string[] => {
    const copy = structuredClone(plan) as any;
    Object.assign(copy.changes[0].desired, edit.desired);
    Object.assign(copy.changes[0].expected.state, edit.desired); // So that only the comparison with the build can object.
    const check = releasePreflight({ verified: w.manifest, built: { configs: edit.configs ?? w.built, target: null }, journals: w.journals, knownGood: new Set() });
    return check(copy.changes[0], copy, w.cloud, w.now, w.policy) as string[];
  };
  assert.deepEqual(codes({}), []);
  assert.deepEqual(codes({ configs: [] }), ["artifact_not_verified"]);
  assert.deepEqual(codes({ configs: w.built.map((item) => ({ ...item, config: text(new TextDecoder().decode(item.config) + " ") })) }), ["artifact_not_verified"]);
  assert.deepEqual(codes({ desired: { lifecycleDigest: "d".repeat(64) } }), ["artifact_differs"]);
});
