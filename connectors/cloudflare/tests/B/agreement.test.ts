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
import { digest } from "../../policy/canonical.ts";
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
  new OperatorActions(w.ledger, register).withdraw(sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node: "principal", identity: "demo-two-agent" }));
  const running = w.ledger.status();
  w.ledger.engageHalt();
  assert.deepEqual(disagreements(w.ledger, register.entries()), []);
  backUp(w.ledger, join(w.dir, "good"), register.entries(), w.now);
  w.ledger.close();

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
    ["DELETE FROM withdrawals", ["withdrawal principal demo-two-agent: missing"]],
  ];
  for (const [i, [sql, expected]] of cases.entries()) {
    const file = edited(w.ledger.path, join(w.dir, `edit-${i}.sqlite`), sql);
    opened(w, file, (ledger) => {
      const found = disagreements(ledger, register.entries()).map((x) => x.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/, "ID").replace(/demo-gefi\/dev\/\d+/, "DAY"));
      assert.deepEqual(found, expected, sql);
      const save = () => backUp(ledger, join(w.dir, `backup-${i}`), register.entries(), w.now);
      // A withdrawal can be in the register only, after a crash. A restore applies it again.
      if (sql.endsWith("withdrawals")) assert.ok(save());
      else assert.throws(save, { code: "integrity_failed" }, sql);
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
    ["DELETE FROM steps WHERE step = 1", [/^step sha256:|^step [0-9a-f]{64}: missing$/]],
    ["UPDATE releases SET state = 'closed'", [`release ${id}: not as recorded`]],
    ["UPDATE releases SET state = 'recovered'", [`release ${id}: not as recorded`]],
    ["DELETE FROM claims", ["claims done: not as recorded"]],
    ["UPDATE claims SET state = 'unknown'", ["claims done: not as recorded", "claims unknown: not as recorded"]],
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
  check("stopped", "UPDATE releases SET state = 'open', reason = NULL", [`release ${id}: not as recorded`]);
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
