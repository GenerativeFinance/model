/**
 * Edits of the ledger file that leave every audit chain whole and every trigger in place. Each one gives something
 * back that was spent or stopped, and `disagreements` has to name it. integration: mock
 */
import assert from "node:assert/strict";
import { copyFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { backUp } from "../../audit/recovery.ts";
import { OperatorActions, Register } from "../../audit/register.ts";
import { disagreements } from "../../audit/review.ts";
import { canonical, digest, type Json } from "../../policy/canonical.ts";
import type { ChangeRequest } from "../../policy/documents.ts";
import { Ledger } from "../../policy/ledger.ts";
import { Releases, why } from "./release.ts";
import { sign, World } from "./world.ts";

/** Do it without the triggers, and then put them back, so that the schema is the one that the code writes. */
function edited(from: string, to: string, sql: string): string {
  copyFileSync(from, to);
  const db = new DatabaseSync(to);
  const triggers = db.prepare("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").all();
  for (const { name } of triggers) db.exec(`DROP TRIGGER ${String(name)}`);
  db.exec("PRAGMA foreign_keys = OFF");
  db.exec(sql);
  assert.equal(Number(db.prepare("SELECT total_changes() AS n").get()!.n) > 0, true, `it changed nothing: ${sql}`);
  for (const { sql: made } of triggers) db.exec(String(made));
  db.close();
  return to;
}
function opened<T>(w: World, file: string, look: (ledger: Ledger) => T): T {
  const ledger = new Ledger(file, w.keyring, w.clock); // Opening it finds nothing wrong.
  try {
    return look(ledger);
  } finally {
    ledger.close();
  }
}

test("an edit that gives something back is named, and no backup is made of it", async (t) => {
  const w = new World();
  t.after(() => w.close());
  const register = new Register(join(w.dir, "register.jsonl"), null, w.clock);
  const plan = w.plan();
  const [first, unused] = [w.approve(plan), w.approve(plan)];
  assert.equal((await w.send(w.change(plan, first))).status, "ok");
  assert.equal((await w.send(w.read())).status, "ok");
  const before = join(w.dir, "before.sqlite");
  w.ledger.copyTo(before);
  new OperatorActions(w.ledger, register).withdraw(sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node: "principal", identity: "demo-two-agent" }));
  const running = w.ledger.status();
  w.ledger.engageHalt();
  assert.deepEqual(disagreements(w.ledger, register.entries()), []);
  backUp(w.ledger, join(w.dir, "good"), register.entries(), w.now);
  w.ledger.close();

  // After a crash a withdrawal can be in the register only. That is no edit, and a restore applies it again.
  opened(w, before, (ledger) => {
    assert.deepEqual(disagreements(ledger, register.entries()), ["withdrawal principal demo-two-agent: missing"]);
    assert.ok(backUp(ledger, join(w.dir, "behind"), register.entries(), w.now));
  });
  const [a, b] = [first, unused].map((x) => x.approval_id) as [string, string];
  const cases: [string, string[]][] = [
    ["UPDATE control SET halted = 0", ["halt: not as recorded"]],
    [`UPDATE control SET halted = 0, halt_seq = ${running.halt_seq}`, ["halt: not as recorded"]],
    ["UPDATE control SET halt_seq = halt_seq + 1", ["halt: not as recorded"]],
    ["UPDATE control SET epoch = epoch - 1", ["epoch: not as recorded"]],
    ["UPDATE control SET epoch = epoch + 1", ["epoch: not as recorded"]],
    [`UPDATE approvals SET used_by = NULL WHERE approval_id = '${a}'`, [`approval demo-gefi/${a}: its use is not as recorded`]],
    [`UPDATE approvals SET used_by = 'x' WHERE approval_id = '${b}'`, [`approval demo-gefi/${b}: its use is not as recorded`]],
    [`UPDATE approvals SET body = replace(body, '"max_cost_microusd":1000', '"max_cost_microusd":2000') WHERE approval_id = '${b}'`, [`approval demo-gefi/${b}: not as recorded`]],
    [`UPDATE approvals SET approval_id = 'approval-x' WHERE approval_id = '${b}'`, ["approval demo-gefi/approval-x: not as recorded", `approval demo-gefi/${b}: missing`]],
    [`DELETE FROM approvals WHERE approval_id = '${a}'`, [`approval demo-gefi/${a}: missing`]],
    ["UPDATE attempts SET state = 'failed' WHERE change = 1", ["attempt ID: not as recorded"]],
    ["UPDATE attempts SET state = 'reserved' WHERE change = 1", ["attempt ID: not as recorded"]],
    ["DELETE FROM attempts WHERE change = 1", ["attempt ID: missing"]],
    ["UPDATE profiles SET epoch = epoch + 1 WHERE project = 'demo-gefi'", ["profile demo-gefi/dev: not as recorded"]],
    ["UPDATE profiles SET body = replace(body, '\"calls_per_day\":', '\"calls_per_day\":1') WHERE project = 'demo-gefi'", ["profile demo-gefi/dev: not as recorded"]],
    ["DELETE FROM profiles WHERE project = 'demo-gefi'", ["profile demo-gefi/dev: missing"]],
    ["UPDATE usage SET calls = 1 WHERE project = 'demo-gefi'", ["usage DAY: less than recorded"]],
    ["DELETE FROM usage WHERE project = 'demo-gefi'", ["usage DAY: less than recorded"]],
    ["DELETE FROM withdrawals", ["withdrawal: not as recorded", "withdrawal principal demo-two-agent: missing"]],
  ];
  for (const [i, [sql, expected]] of cases.entries()) {
    const file = edited(w.ledger.path, join(w.dir, `edit-${i}.sqlite`), sql);
    opened(w, file, (ledger) => {
      const found = disagreements(ledger, register.entries()).map((x) => x.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/, "ID").replace(/demo-gefi\/dev\/\d+/, "DAY"));
      assert.deepEqual(found, expected, sql);
      assert.throws(() => backUp(ledger, join(w.dir, `backup-${i}`), register.entries(), w.now), { code: "integrity_failed" }, sql);
    });
  }
});

test("a release, its steps, its approval and its calls are named when the file says something else", async (t) => {
  const x = new Releases();
  t.after(x.close);
  const m = x.single([50, 100]);
  assert.equal(why(await x.step(m)), "ok");
  const { ledger } = x.w;
  assert.deepEqual(disagreements(ledger), []);
  const { steps, releases, claims } = ledger.rows();
  assert.deepEqual([steps.map((s) => s.state), releases.map((r) => r.state), claims.map((c) => c.state)], [["done", "done", "pending"], ["open"], ["done"]]);
  const step = (n: number): string => `step ${steps[n]!.plan_digest}/${n}: not as recorded`;
  const id = releases[0]!.release;
  const cases: [string, (string | RegExp)[]][] = [
    ["UPDATE approvals SET used_by = NULL", [`approval demo-gefi/${m.approval.approval_id}: its use is not as recorded`]],
    ["UPDATE steps SET state = 'pending', attempt = NULL WHERE step = 1", [step(1)]],
    ["UPDATE steps SET state = 'pending' WHERE step = 1", [step(1)]],
    ["UPDATE steps SET state = 'failed' WHERE step = 1", [step(1), `release ${id}: not as recorded`]],
    ["UPDATE steps SET attempt = 'x' WHERE step = 1", [step(1)]],
    ["UPDATE steps SET state = 'done' WHERE step = 2", [step(2)]],
    ["DELETE FROM steps WHERE step = 1", [/^attempt [^ ]+: not as recorded$/, /^step sha256:|^step [0-9a-f]{64}: missing$/]],
    ["UPDATE releases SET state = 'closed'", [`release ${id}: not as recorded`]],
    ["UPDATE releases SET state = 'recovered'", [`release ${id}: not as recorded`]],
    ["DELETE FROM claims", ["claims: not as recorded"]],
    ["UPDATE claims SET state = 'unknown'", ["claims: not as recorded"]],
    ["UPDATE usage SET calls = 1", [/^usage .*: less than recorded$/]], // One question about the profile and one admission.
  ];
  const check = (name: string, sql: string, expected: readonly (string | RegExp)[]): void => {
    const found = opened(x.w, edited(ledger.path, join(x.w.dir, `${name}.sqlite`), sql), (l) => disagreements(l));
    assert.equal(found.length, expected.length, `${sql}: ${found.join(", ")}`);
    for (const [i, e] of expected.entries()) typeof e === "string" ? assert.equal(found[i], e, sql) : assert.match(found[i]!, e, sql);
  };
  for (const [i, [sql, expected]] of cases.entries()) check(`edit-${i}`, sql, expected);
  ledger.stopRelease({ principal: { kind: "agent", id: "demo-gefi-agent" }, task: "task-one", session: "session-one" }, String(steps[0]!.plan_digest));
  assert.deepEqual(disagreements(ledger), []);
  check("stopped", "UPDATE releases SET state = 'open', reason = NULL", [`release ${id}: not as recorded`, /^usage .*: less than recorded$/]); // An open one would still hold all of its cost.
});

test("a reservation costs a call too, and a step that a person settled does not become unknown again", (t) => {
  const x = new Releases();
  t.after(x.close);
  const m = x.single([100]);
  const { w } = x;
  const part = { request: w.change(m.plan as never, m.approval) as unknown as ChangeRequest, plan: m.plan };
  const caller = { principal: { kind: "agent", id: "demo-gefi-agent" }, task: "task-one", session: "session-one" } as const;
  w.ledger.reserveRelease(caller, "demo-gefi", "dev", [part], (p, ref) => w.references.resolve(p, ref), () => m.plan.base_state_digest);
  assert.deepEqual(disagreements(w.ledger), []);
  const found = opened(w, edited(w.ledger.path, join(w.dir, "edit.sqlite"), "UPDATE usage SET calls = 0"), (l) => disagreements(l));
  assert.match(found.join(), /^usage [^,]*: less than recorded$/);

  const { attempt } = w.ledger.admit(caller, w.change(m.plan as never, m.approval) as never, (p, ref) => w.references.resolve(p, ref), m.plan as never);
  const { grant } = w.ledger.stepsOf(digest(m.plan))[0]!;
  w.ledger.sendStep(attempt, 1, w.profile().vault[1]!.handle, { operation: grant.operation, observed: grant.before_digest, bodies: [grant.body_digest!], result: null, newest: null, beside: null });
  w.ledger.finish(attempt, "unknown");
  x.operator("gefi.cloudflare.resolution.v1", { attempt, finding: "not_applied" });
  assert.deepEqual([x.states(m)[0], disagreements(w.ledger)], ["failed", []]);
  const back = edited(w.ledger.path, join(w.dir, "back.sqlite"), "UPDATE steps SET state = 'unknown' WHERE step = 0");
  assert.match(opened(w, back, (l) => disagreements(l)).join(), /^step [0-9a-f]{64}\/0: not as recorded$/);
});

test("what an attempt, a release or a claim was made for cannot be edited, whatever its state says", async (t) => {
  const x = new Releases();
  t.after(x.close);
  const { w } = x;
  const m = x.single([50, 100]);
  assert.equal(why(await x.step(m)), "ok");
  const key = digest("a claim that is still open");
  w.ledger.claim(key, digest("its request"), 60);
  w.ledger.withdraw(sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node: "principal", identity: "demo-two-agent" }));
  assert.deepEqual(disagreements(w.ledger), []);
  const id = w.ledger.rows().releases[0]!.release;
  const later = 9_999_999_999;
  const cases: [string, RegExp][] = [
    [`UPDATE attempts SET bound = json_set(bound, '$.approval_expires', ${later})`, /^attempt [^ ]+: not as recorded/],
    ["UPDATE attempts SET resource_key = 'other'", /^attempt [^ ]+: not as recorded/],
    ["UPDATE attempts SET idempotency_key = NULL", /^attempt [^ ]+: not as recorded/],
    [`UPDATE steps SET grant_body = json_set(grant_body, '$.expires', ${later}) WHERE step = 2`, /^attempt [^ ]+: not as recorded/],
    ["UPDATE steps SET grant_body = json_set(grant_body, '$.body_digest', 'x') WHERE step = 2", /^attempt [^ ]+: not as recorded/],
    [`UPDATE sequences SET bound = json_set(bound, '$.plan_expires', ${later})`, /^attempt [^ ]+: not as recorded/],
    ["UPDATE sequences SET depends_on = '[]', position = 1", /^attempt [^ ]+: not as recorded/],
    ["UPDATE releases SET opened_at = 0", /^attempt [^ ]+: not as recorded/],
    ["UPDATE approvals SET reviewer = 'reviewer-two'", /^approval [^ ]+: not as recorded$/],
    ["UPDATE claims SET response = '{\"ok\":true}' WHERE state = 'done'", /^claims: not as recorded$/],
    ["UPDATE claims SET request_digest = 'x' WHERE state = 'running'", /^claims: not as recorded$/],
    ["UPDATE claims SET key = 'x' WHERE state = 'done'", /^claims: not as recorded$/],
    ["DELETE FROM claims WHERE state = 'running'", /^claims: not as recorded$/],
    ["UPDATE withdrawals SET identity = 'demo-gefi-agent-two'", /^withdrawal: not as recorded$/],
    ["DELETE FROM withdrawals", /^withdrawal: not as recorded$/],
    ["UPDATE control SET last_time = last_time - 1", /^time: earlier than recorded$/],
    ["UPDATE usage SET cost = max(0, cost - 1) WHERE cost > 0", /^usage [^ ]+: less than recorded$/],
  ];
  for (const [i, [sql, expected]] of cases.entries()) {
    const found = opened(w, edited(w.ledger.path, join(w.dir, `content-${i}.sqlite`), sql), (l) => disagreements(l));
    assert.ok(found.some((f) => expected.test(f)), `${sql}: ${found.join(", ")}`);
  }
  assert.ok(id);
});

test("an approval that is edited together with its digest is named", (t) => {
  const w = new World();
  t.after(() => w.close());
  const approval = w.approve(w.plan());
  const body = { ...approval, max_cost_microusd: 999_999 };
  const sql = `UPDATE approvals SET body = '${canonical(body as unknown as Json)}', digest = '${digest(body as unknown as Json)}'`;
  assert.deepEqual(disagreements(w.ledger), []);
  const found = opened(w, edited(w.ledger.path, join(w.dir, "edit.sqlite"), sql), (l) => disagreements(l));
  assert.deepEqual(found, [`approval demo-gefi/${approval.approval_id}: not as recorded`]);
});

test("refusals and repeated requests that cost a call are part of the least that a day has used", async (t) => {
  const w = new World();
  t.after(() => w.close());
  const plan = w.plan();
  const approval = w.approve(plan);
  const change = w.change(plan, approval);
  assert.equal((await w.send(change)).status, "ok");
  assert.equal((await w.send(change)).status, "ok");
  assert.equal((await w.send(w.read({ ref: w.ref("worker-a", "demo-two") }))).status, "denied");
  assert.equal(w.ledger.usage("demo-gefi", "dev").calls, 3);
  assert.deepEqual(disagreements(w.ledger), []);
  const found = opened(w, edited(w.ledger.path, join(w.dir, "edit.sqlite"), "UPDATE usage SET calls = calls - 1 WHERE project = 'demo-gefi'"), (l) => disagreements(l));
  assert.match(found.join(), /^usage [^,]*: less than recorded$/);
});

test("a host does not start work with a ledger whose tables were edited", (t) => {
  const w = new World();
  t.after(() => w.close());
  w.approve(w.plan());
  const file = edited(w.ledger.path, join(w.dir, "edit.sqlite"), "UPDATE approvals SET used_by = 'x'");
  const good = w.ledger;
  assert.doesNotThrow(() => w.adopt(good));
  opened(w, file, (ledger) => assert.throws(() => w.adopt(ledger), { code: "integrity_failed" }));
  w.ledger = good;
  const x = new Releases();
  t.after(x.close);
  const other = edited(x.w.ledger.path, join(x.w.dir, "edit.sqlite"), "UPDATE control SET halt_seq = 9");
  opened(x.w, other, (ledger) => assert.throws(() => x.build(ledger), { code: "integrity_failed" }));
});

test("events from before these digests existed are still accepted, and what they do show is still compared", async (t) => {
  const x = new Releases();
  t.after(x.close);
  const { w } = x;
  // An older version wrote null in these two fields.
  const { journal } = w.ledger;
  const append = journal.append.bind(journal);
  const older = ["approval_recorded", "claimed", "claim_closed", "admitted", "release_reserved", "withdrawn"];
  journal.append = (chain, at, epoch, event) => {
    if (!older.includes(event.event)) return append(chain, at, epoch, event);
    const keeps = ["admitted", "release_reserved", "claimed"].includes(event.event);
    return append(chain, at, epoch, { ...event, response_digest: null, request_digest: keeps ? event.request_digest : null });
  };
  assert.equal(why(await x.step(x.single([50, 100]))), "ok");
  w.ledger.withdraw(sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node: "principal", identity: "demo-two-agent" }));
  assert.deepEqual(disagreements(w.ledger), []);
  for (const [i, sql] of ["DELETE FROM claims", "UPDATE claims SET state = 'unknown'", "INSERT INTO claims SELECT 'x', request_digest, state, until, response FROM claims"].entries()) {
    const found = opened(w, edited(w.ledger.path, join(w.dir, `old-${i}.sqlite`), sql), (l) => disagreements(l));
    assert.deepEqual(found, ["claims: not as recorded"], sql);
  }
});
