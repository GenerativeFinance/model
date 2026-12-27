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

test("the approval of a release belongs to its plan from the reservation on", async (t) => {
  const x = new Releases();
  t.after(x.close);
  const m = x.single([50, 100]);
  assert.equal(why(await x.step(m)), "ok");
  assert.deepEqual(disagreements(x.w.ledger), []);
  const path = x.w.ledger.path;
  const file = edited(path, join(x.w.dir, "edit.sqlite"), "UPDATE approvals SET used_by = NULL");
  assert.deepEqual(opened(x.w, file, (l) => disagreements(l)), [`approval demo-gefi/${m.approval.approval_id}: its use is not as recorded`]);
});
