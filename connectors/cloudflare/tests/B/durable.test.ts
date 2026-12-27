/** What has to survive: a rotation in the middle of a change, a clock that jumps, an older file, a write that was cut. */
import assert from "node:assert/strict";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { ledgerFormat, migrate } from "../../audit/migrate.ts";
import { boundedClock } from "../../policy/clock.ts";
import { Ledger } from "../../policy/ledger.ts";
import { sha256 } from "../../policy/canonical.ts";
import { sign, World } from "./world.ts";

function world(t: TestContext): World {
  const w = new World();
  t.after(() => w.close());
  return w;
}

test("a clock that disagrees with the time that has passed is never believed again", () => {
  let [wall, passed] = [1000.4, 50];
  const clocks = { wall: () => wall, monotonic: () => passed, tolerance: 5 };
  const made = (more = {}): (() => number) => boundedClock({ ...clocks, ...more });
  const refused = (clock: () => number, why: string): void => assert.throws(clock, { code: "clock_moved_backwards" }, why);
  const steady = made();
  assert.equal(steady(), 1000);
  [wall, passed] = [4600.4, 3650];
  assert.equal(steady(), 4600, "an hour in which nobody asked");
  wall += 5;
  assert.equal(steady(), 4605, "a correction within the tolerance");
  for (const [name, w, p] of [["forward", 5.1, 0], ["back", -5.1, 0], ["the wall clock stood still", 0, 5.1], ["no number", NaN, 0], ["the monotonic clock ran back", -1, -1]] as const) {
    [wall, passed] = [1000, 50];
    const clock = made();
    [wall, passed] = [wall + w, passed + p];
    refused(clock, name);
    [wall, passed] = [1000, 50];
    refused(clock, `${name}: also when the clock is right again`);
  }
  [wall, passed] = [1000, 50];
  assert.equal(made({ notBefore: 1000 })(), 1000);
  refused(made({ notBefore: 1001 }), "before the last checkpoint");
  for (const tolerance of [0, -1, NaN]) assert.throws(() => made({ tolerance }), { code: "clock_moved_backwards" }, String(tolerance));
  assert.ok(Math.abs(boundedClock()() - Date.now() / 1000) < 2);
});

test("without a clock nothing is allowed, and a halt and a withdrawal still work", async (t) => {
  const w = world(t);
  await w.send(w.read());
  const before = w.ledger.status().last_time;
  const broken = new Ledger(w.ledger.path, w.keyring, () => { throw new Error("no clock"); });
  t.after(() => broken.close());
  const plan = w.plan();
  const approval = w.approval(plan);
  assert.throws(() => broken.recordApproval(sign("reviewer", approval)), { code: "clock_moved_backwards" });
  assert.equal(w.events().at(-1)!.reason ?? w.events("_host").at(-1)!.reason, "clock_moved_backwards", "the refusal is recorded");
  broken.withdraw(sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node: "principal", identity: "demo-gefi-agent" }));
  assert.ok(w.ledger.withdrawn("principal", "demo-gefi-agent"));
  broken.engageHalt();
  assert.deepEqual([w.ledger.status().halted, w.ledger.status().last_time], [true, before]);
  assert.deepEqual(broken.recover(), { cancelled: 0, unknown: 0, failed: 0 });
});

/** The same file as the version before would have written it: without the column `beside`. */
function older(w: World, path: string, edit = (_: DatabaseSync): void => {}): void {
  w.ledger.copyTo(path);
  const db = new DatabaseSync(path, { enableForeignKeyConstraints: false });
  const objects = db.prepare("SELECT name, sql FROM sqlite_master WHERE tbl_name = 'steps' AND sql IS NOT NULL").all() as { name: string; sql: string }[];
  const table = objects.find((o) => o.name === "steps")!.sql.replace("newest TEXT, beside TEXT,", "newest TEXT,");
  db.exec("CREATE TEMP TABLE kept AS SELECT plan_digest, step, grant_body, state, attempt, version, newest FROM steps; DROP TABLE steps;");
  db.exec(`${table}; INSERT INTO steps SELECT * FROM kept; DROP TABLE kept;`);
  for (const o of objects.filter((x) => x.name !== "steps")) db.exec(o.sql);
  edit(db);
  db.close();
}

test("a ledger of the version before is named, refused, and moved to a new file on purpose", async (t) => {
  const w = world(t);
  await w.send(w.read());
  const plan = w.plan();
  await w.send(w.change(plan, w.approve(plan)));
  const [old, target] = [join(w.dir, "old.sqlite"), join(w.dir, "new.sqlite")];
  older(w, old);
  const raw = sha256(readFileSync(old));
  assert.deepEqual([ledgerFormat(w.ledger.path), ledgerFormat(old), ledgerFormat(join(w.dir, "none"))], ["current", "wave-4", "unreadable"]);
  assert.throws(() => new Ledger(old, w.keyring, w.clock), { code: "integrity_failed" });
  const epoch = w.ledger.status().epoch;
  const done = migrate(old, target, w.keyring, w.clock);
  assert.equal(sha256(readFileSync(old)), raw, "the old file is only read");
  assert.deepEqual([done.from, done.minimum_epoch, done.rows["approvals"], done.rows["attempts"], done.interrupted], ["wave-4", epoch + 1, 1, 2, { cancelled: 0, unknown: 0, failed: 0 }]);
  assert.equal(done.heads["demo-gefi"], w.ledger.journal.head("demo-gefi")!.digest);
  const ledger = new Ledger(target, w.keyring, w.clock);
  assert.deepEqual([ledger.status().halted, ledger.status().epoch], [true, epoch + 1]);
  assert.deepEqual(ledger.attempts(), w.ledger.attempts());
  ledger.journal.verify("demo-gefi", done.heads["demo-gefi"]);
  w.ledger.close();
  w.adopt(ledger);
  w.release();
  assert.equal((await w.send(w.read())).status, "denied", "an old activation counts no more");
  w.activate(w.profile());
  assert.equal((await w.send(w.read())).status, "ok");
  assert.throws(() => migrate(old, target, w.keyring, w.clock), { code: "restore_target_exists" });
});

test("a migration settles what was running, and refuses every file that it does not know exactly", async (t) => {
  const w = world(t);
  const plan = w.plan();
  const request = w.change(plan, w.approve(plan));
  const caller = { principal: { kind: "agent" as const, id: "demo-gefi-agent" }, task: "task-one", session: "session-one" };
  w.ledger.admit(caller, request as never, (p, ref) => w.references.resolve(p, ref), plan);
  const made = (name: string, edit?: (db: DatabaseSync) => void): string => { const path = join(w.dir, name); older(w, path, edit); return path; };
  assert.deepEqual(migrate(made("running"), join(w.dir, "settled"), w.keyring, w.clock).interrupted, { cancelled: 1, unknown: 0, failed: 0 });
  const cases: [string, (db: DatabaseSync) => void][] = [
    ["one trigger less", (db) => db.exec("DROP TRIGGER approvals_no_delete")],
    ["one table more", (db) => db.exec("CREATE TABLE extra (a INTEGER) STRICT")],
    ["an event was edited", (db) => { const sql = String(db.prepare("SELECT sql FROM sqlite_master WHERE name = 'audit_no_update'").get()!.sql); db.exec("DROP TRIGGER audit_no_update; UPDATE audit SET body = replace(body, 'demo-gefi', 'demo-two') WHERE seq = 1"); db.exec(sql); }],
    ["a row that points to nothing", (db) => db.exec("INSERT INTO steps VALUES ('x', 1, '{}', 'pending', NULL, NULL, NULL)")],
  ];
  for (const [name, edit] of cases) {
    const target = join(w.dir, `target ${name}`);
    assert.throws(() => migrate(made(name, edit), target, w.keyring, w.clock), { code: "integrity_failed" }, name);
    assert.ok(!existsSync(target) && !existsSync(`${target}.migrating`), `${name}: nothing is left`);
  }
  // One damaged byte in an index. The rows can all be read, and only SQLite's own check sees it.
  const bent = made("bent index");
  const db = new DatabaseSync(bent, { readOnly: true });
  const { root, size } = db.prepare("SELECT rootpage AS root, (SELECT page_size FROM pragma_page_size) AS size FROM sqlite_master WHERE name = 'sqlite_autoindex_approvals_2'").get() as { root: number; size: number };
  const id = String(db.prepare("SELECT digest FROM approvals").get()!.digest);
  db.close();
  const raw = readFileSync(bent);
  const at = raw.indexOf(id, (root - 1) * size);
  assert.ok(at > 0 && at < root * size, "the index holds the approval");
  raw[at] = raw[at]! === 0x61 ? 0x62 : 0x61;
  writeFileSync(bent, raw);
  assert.throws(() => migrate(bent, join(w.dir, "never"), w.keyring, w.clock), { code: "integrity_failed" }, "a bent index");
  const junk = join(w.dir, "junk");
  writeFileSync(junk, "no database");
  for (const path of [junk, join(w.dir, "none")]) assert.throws(() => migrate(path, join(w.dir, "never"), w.keyring, w.clock), { code: "integrity_failed" }, path);
  // A present file needs no migration. Copying it through one would only lose its activations.
  assert.throws(() => migrate(w.ledger.path, join(w.dir, "never"), w.keyring, w.clock), { code: "plan_mismatch" });
});
