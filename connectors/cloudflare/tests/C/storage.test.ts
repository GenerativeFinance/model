/** #67: D1, R2, KV, Queues, Durable Objects. */
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { ResourceGraph } from "../../inventory/graph.ts";
import { compareMigrations, groupOf, prefixContains, SCHEMA_STATEMENT } from "../../storage/read/index.ts";
import { schemaDigest } from "../../storage/read/d1.ts";
import { ACCOUNT_A, CANARY, demoCloud, fakeId, fail, find, fullApprovals, ok, scan, scopeA } from "./cloud.ts";

const scope = scopeA({ approvals: fullApprovals });
const migrations = [{ name: "0001_init.sql", sha256: "a" }, { name: "0002_more.sql", sha256: "b" }];

test("migration status comes from a ledger and is otherwise unknown", async () => {
  assert.equal(compareMigrations(undefined).status, "unknown");
  assert.equal(compareMigrations({ migrations }).status, "unknown");
  assert.deepEqual(compareMigrations({ migrations, ledger: [{ name: "0001_init.sql" }] }), { status: "pending", applied: 1, pending: ["0002_more.sql"] });
  assert.equal(compareMigrations({ migrations, ledger: migrations }).status, "current");
  assert.equal(compareMigrations({ migrations, ledger: [{ name: "0002_more.sql" }] }).status, "diverged");
  assert.equal(compareMigrations({ migrations, ledger: [{ name: "0001_init.sql", sha256: "changed" }] }).status, "diverged");
  assert.equal(compareMigrations({ migrations: [], ledger: [{ name: "0001_init.sql" }] }).status, "diverged");
  const { snapshot } = await scan();
  assert.equal(find(snapshot, "d1_database").attrs["migration_status"], "unknown");
  assert.ok(snapshot.gaps.some((gap) => gap.code === "ledger_missing"));
});

test("the schema is read through one fixed template and shows names, not definitions", async () => {
  const cloud = demoCloud();
  const { snapshot } = await scan({ cloud, scope });
  const [call, ...rest] = cloud.calls.filter((item) => item.operation === "d1.schema");
  assert.deepEqual(rest, []);
  assert.deepEqual(call?.query, { template: SCHEMA_STATEMENT.id });
  assert.deepEqual(find(snapshot, "d1_database").attrs["schema_objects"], ["table:users"]);
  assert.ok(!JSON.stringify(snapshot).includes("CREATE TABLE"));
});

test("schema drift against the reviewed digest is reported", async () => {
  const objects = [{ type: "table", name: "users", table: "users", sql: `CREATE   TABLE users (id TEXT DEFAULT '${CANARY}')` }];
  const status = async (digest: string): Promise<unknown> => {
    const { snapshot } = await scan({ scope, storage: { baselines: { "d1-a": { migrations, ledger: migrations, schemaDigest: digest } } } });
    return find(snapshot, "d1_database").attrs["migration_status"];
  };
  assert.equal(await status(schemaDigest(objects)), "current");
  assert.equal(await status(schemaDigest([{ ...objects[0]!, sql: "CREATE TABLE users (id INTEGER)" }])), "diverged");
});

test("rows, extra columns or extra statements in a schema answer are refused", async () => {
  for (const answer of [
    [{ results: [{ type: "table", name: "users", tbl_name: "users", sql: "x", email: CANARY }] }],
    [{ results: [{ id: 1, email: CANARY }] }],
    [{ results: [] }, { results: [{ email: CANARY }] }],
    { results: [] },
  ]) {
    const { snapshot } = await scan({ cloud: demoCloud().item("d1.schema", ACCOUNT_A, answer, "d1-a"), scope });
    assert.equal(find(snapshot, "d1_database").attrs["schema_objects"], undefined);
    assert.ok(snapshot.gaps.some((gap) => gap.code === "malformed" && gap.operation === "d1.schema"));
    assert.ok(!JSON.stringify(snapshot).includes(CANARY));
  }
});

test("without approval there is no schema, key or object read", async () => {
  const cloud = demoCloud();
  const { snapshot } = await scan({ cloud });
  assert.deepEqual(cloud.calls.filter((call) => ["d1.schema", "kv.keys", "r2.objects"].includes(call.operation)), []);
  assert.deepEqual(snapshot.gaps.filter((gap) => gap.code === "approval_required").map((gap) => gap.operation).sort(), ["d1.schema", "kv.keys", "r2.objects"]);
});

test("a prefix grants its own subtree and nothing beside it", () => {
  assert.ok(prefixContains("reports/", "reports/a/b.csv"));
  for (const key of ["reports", "reports-private/a", "Reports/a", "reports/../private/a", "reports/%2e%2e/private", "reports/%252e%252e/private", "reports/./a", "reports/a\u0000b", "reports\\..\\x/../y"]) assert.ok(!prefixContains("reports/", key), key);
  for (const prefix of ["", "/", "reports", "/reports/", "a/../b/"]) assert.ok(!prefixContains(prefix, `${prefix}x`), prefix);
});

test("object listings follow pages, stay inside the prefix and return counts only", async () => {
  const cloud = demoCloud().list("r2.objects", ACCOUNT_A, Array.from({ length: 250 }, (_, index) => ({ key: `reports/${CANARY}-${index}`, size: 2, ...(index < 3 ? { last_modified: `2025-12-0${index + 1}T00:00:00Z`, storage_class: "Standard" } : {}) })), "bucket-a");
  const { snapshot } = await scan({ cloud, scope });
  assert.deepEqual(find(snapshot, "r2_bucket").facts, {
    bytes_seen: 500, objects_complete: true, objects_seen: 250, prefixes_read: 1, objects_oldest: "2025-12-01T00:00:00.000Z", objects_newest: "2025-12-03T00:00:00.000Z",
    objects_undated: 247, storage_classes: ["Standard=3", "unknown=247"],
  });
  assert.ok(cloud.calls.filter((call) => call.operation === "r2.objects").every((call) => call.query["prefix"] === "reports/"));
  assert.ok(!JSON.stringify(snapshot).includes(CANARY));

  cloud.fault = ({ operation }) => (operation === "r2.objects" ? ok([{ key: "reports/a", size: 1 }, { key: "private/b", size: 9 }]) : undefined);
  const { snapshot: strayed } = await scan({ cloud, scope });
  assert.deepEqual(find(strayed, "r2_bucket").facts["objects_seen"], 1);
  assert.equal(find(strayed, "r2_bucket").facts["objects_complete"], false);
  assert.ok(strayed.gaps.some((gap) => gap.code === "ownership_mismatch" && gap.kind === "r2_bucket"));

  cloud.fault = ({ operation, query }) => (operation === "r2.objects" && query["cursor"] !== undefined ? fail("timeout") : undefined);
  const { snapshot: partial } = await scan({ cloud, scope });
  assert.equal(find(partial, "r2_bucket").facts["objects_complete"], false);
});

test("key summaries show only groups the host named", async () => {
  assert.equal(groupOf("session:abc", ["session"]), "session");
  for (const key of ["customer-42:abc", "session", "SESSION:x", ":x", ""]) assert.equal(groupOf(key, ["session"]), "other");
  const { snapshot } = await scan({ scope });
  assert.deepEqual(find(snapshot, "kv_namespace").facts["key_groups"], ["other=1", "session=2"]);
});

test("a cycle of dead-letter queues is mapped and does not loop", async () => {
  const cloud = demoCloud().list("queues.consumers", ACCOUNT_A, [{ consumer_id: "con-2", type: "worker", script_name: "worker-a", dead_letter_queue: "queue-a" }], fakeId("q-dlq"));
  const { snapshot } = await scan({ cloud });
  const graph = new ResourceGraph(snapshot);
  const start = find(snapshot, "queue", "queue-a").ref;
  const reached = graph.dependents(start).visits.map((visit) => visit.node.label);
  assert.ok(reached.length > 0 && new Set(graph.dependents(start).visits.map((visit) => visit.node.ref)).size === reached.length);
});

test("consumers may use the older script field, and a missing one is a gap", async () => {
  const cloud = demoCloud().list("queues.consumers", ACCOUNT_A, [{ consumer_id: "c1", type: "worker", script: "worker-a" }, { consumer_id: "c2", type: "worker" }, { consumer_id: "c3", type: "http_pull" }], fakeId("q-a"));
  const { snapshot } = await scan({ cloud });
  assert.equal(snapshot.edges.filter((edge) => edge.kind === "handled_by").length, 1);
  assert.equal(snapshot.gaps.filter((gap) => gap.code === "link_missing" && gap.operation === "queues.consumers").length, 1);
});

test("an inaccessible binding target is unknown, not missing", async () => {
  const cloud = demoCloud();
  cloud.fault = ({ operation }) => (operation === "d1.list" ? fail("denied") : undefined);
  const { snapshot } = await scan({ cloud });
  assert.equal(snapshot.unresolved.find((item) => item.targetKind === "d1_database")?.status, "unknown");
});

test("a jurisdiction outside the known list is not passed through", async () => {
  const cloud = demoCloud().list("d1.list", ACCOUNT_A, [{ uuid: "d1-a", name: "db-a", jurisdiction: CANARY }]);
  const { snapshot } = await scan({ cloud });
  assert.equal(find(snapshot, "d1_database").attrs["jurisdiction"], "other");
  assert.ok(!JSON.stringify(snapshot).includes(CANARY));
});

test("the schema statement lists every table except SQLite's own", () => {
  const database = new DatabaseSync(":memory:");
  database.exec("CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT); CREATE TABLE sqlitedata (id TEXT UNIQUE); CREATE INDEX by_id ON sqlitedata (id)");
  const names = database.prepare(SCHEMA_STATEMENT.sql).all().map((row) => `${row["type"]}:${row["name"]}`);
  database.close();
  assert.deepEqual(names, ["index:by_id", "table:jobs", "table:sqlitedata"]);
});
