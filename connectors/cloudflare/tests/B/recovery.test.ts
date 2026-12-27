import assert from "node:assert/strict";
import { copyFileSync, readFileSync, writeFileSync, existsSync, statSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { backUp, restore } from "../../audit/recovery.ts";
import { OperatorActions, readRegister, Register } from "../../audit/register.ts";
import { disagreements, exportChain, gaps, trace, verifyExport } from "../../audit/review.ts";
import { digest } from "../../policy/canonical.ts";
import { Ledger } from "../../policy/ledger.ts";
import { ok, sign, World } from "./world.ts";

function world(t: TestContext): World {
  const w = new World();
  t.after(() => w.close());
  return w;
}
const withdrawal = (node: string, identity: string) => sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node, identity });
const release = (w: World) => sign("operator", { contract: "gefi.cloudflare.halt-release.v1", halt_seq: w.ledger.status().halt_seq });

test("a restore brings back no approval, activation, cursor or withdrawn identity", async (t) => {
  const w = world(t);
  const register = new Register(join(w.dir, "register.jsonl"), null, w.clock);
  register.note("epoch", String(w.ledger.status().epoch));
  const operator = new OperatorActions(w.ledger, register);
  const plan = w.plan();
  const [used, unused] = [w.approve(plan), w.approve(plan)];
  const request = w.change(plan, used);
  w.provider.reply = (c) => ok([], c.cursor === null ? "2" : null);
  const list = w.read({ operation: "list", ref: w.ref("acct-a") });
  const cursor = (await w.send(list)).next_cursor;
  const noted = backUp(w.ledger, join(w.dir, "backup"), register.entries(), w.now);
  assert.equal(statSync(join(w.dir, "backup", "authority.sqlite")).mode & 0o777, 0o600);

  // After the backup: the approval is used, an agent is withdrawn, and the policy moves on.
  assert.equal((await w.send(request)).status, "ok");
  operator.withdraw(withdrawal("principal", "demo-two-agent"));
  w.ledger.engageHalt();
  const { epoch, head } = operator.release(release(w));
  assert.deepEqual(operator.unregistered(), []);
  w.ledger.close();

  w.now += 60;
  const target = join(w.dir, "restored.sqlite");
  assert.throws(() => readRegister(register.path, "0".repeat(64)), { code: "register_required" });
  const entries = readRegister(register.path, head);
  assert.throws(() => restore(join(w.dir, "backup"), noted, target, entries.slice(0, 0), w.keyring, w.clock), { code: "register_required" });
  assert.throws(() => restore(join(w.dir, "backup"), digest("other"), target, entries, w.keyring, w.clock), { code: "backup_invalid" });
  // A register that is long enough and has the right withdrawals, but is not the one of this backup.
  const other = new Register(join(w.dir, "other.jsonl"), null, w.clock);
  for (const { item } of [...entries, ...entries]) other.note(item.node, item.identity);
  assert.throws(() => restore(join(w.dir, "backup"), noted, target, readRegister(other.path, digest(other.entries().at(-1)!)), w.keyring, w.clock), { code: "register_required" });
  assert.ok(!existsSync(target));
  const receipt = restore(join(w.dir, "backup"), noted, target, entries, w.keyring, w.clock);
  assert.deepEqual([receipt.minimum_epoch, receipt.withdrawals_replayed, receipt.backup_age_seconds], [epoch, 1, 60]);
  assert.throws(() => restore(join(w.dir, "backup"), noted, target, entries, w.keyring, w.clock), { code: "restore_target_exists" });

  w.adopt(new Ledger(target, w.keyring, w.clock));
  const calls = w.provider.touched;
  assert.equal((await w.send(w.read())).reason, "halted");
  w.release();
  assert.equal(w.ledger.status().epoch, epoch + 1);
  assert.equal((await w.send(w.read())).reason, "profile_unknown", "profiles must be activated again");
  for (const p of w.profiles.values()) w.ledger.activateProfile(sign("issuer", p));
  for (const approval of [used, unused]) {
    assert.equal((await w.send(w.change(plan, approval))).reason, "epoch_stale");
    assert.throws(() => w.ledger.recordApproval(sign("reviewer", approval)), { code: "epoch_stale" });
  }
  assert.equal((await w.send(w.read({ operation: "list", ref: w.ref("acct-a"), cursor }))).reason, "cursor_invalid");
  assert.equal((await w.send(w.read({}, "demo-two"), w.context("demo-two"))).reason, "principal_revoked");
  assert.equal(w.provider.touched, calls);
  assert.equal((await w.send(w.read())).status, "ok");
});

test("a changed backup, ledger, register or export is found", async (t) => {
  const w = world(t);
  await w.send(w.read());
  const noted = backUp(w.ledger, join(w.dir, "backup"), [], w.now);
  const file = join(w.dir, "backup", "authority.sqlite");
  const raw = readFileSync(file);
  raw[raw.length - 100]! ^= 1;
  writeFileSync(file, raw);
  assert.throws(() => restore(join(w.dir, "backup"), noted, join(w.dir, "r.sqlite"), [], w.keyring, w.clock), { code: "backup_invalid" });

  const { lines, head } = exportChain(w.ledger.journal, "demo-gefi");
  assert.equal(verifyExport(lines, head!).length, w.events().length);
  const rows = lines.trimEnd().split("\n");
  const broken = [lines.replace("demo-gefi-agent", "demo-gefi-other"), `${rows.slice(1).join("\n")}\n`, `${rows.slice(0, -1).join("\n")}\n`, `${[rows[1], rows[0], ...rows.slice(2)].join("\n")}\n`];
  for (const bad of broken) assert.throws(() => verifyExport(bad, head!), { code: "integrity_failed" });

  w.ledger.close();
  const attacks = [
    "DROP TRIGGER audit_no_update; UPDATE audit SET body = replace(body, 'agent', 'other')",
    "DROP TRIGGER approvals_single_use; CREATE TRIGGER approvals_single_use BEFORE UPDATE ON approvals WHEN 0 BEGIN SELECT 1; END",
    "DROP TRIGGER audit_no_delete; DELETE FROM audit WHERE seq = 1",
  ];
  for (const [i, sql] of attacks.entries()) {
    const copy = join(w.dir, `copy-${i}.sqlite`);
    copyFileSync(w.ledger.path, copy);
    const db = new DatabaseSync(copy);
    db.exec(sql);
    db.close();
    assert.throws(() => new Ledger(copy, w.keyring, w.clock), { code: "integrity_failed" });
  }
  // A cut tail keeps a valid chain. Only the head that was noted elsewhere shows it.
  const cut = join(w.dir, "cut.sqlite");
  copyFileSync(w.ledger.path, cut);
  const db = new DatabaseSync(cut);
  const trigger = String(db.prepare("SELECT sql FROM sqlite_master WHERE name = 'audit_no_delete'").get()!.sql);
  db.exec("DROP TRIGGER audit_no_delete; DELETE FROM audit WHERE chain = 'demo-gefi' AND seq = (SELECT max(seq) FROM audit WHERE chain = 'demo-gefi')");
  db.exec(trigger);
  db.close();
  const shortened = new Ledger(cut, w.keyring, w.clock);
  t.after(() => shortened.close());
  assert.throws(() => shortened.journal.verify("demo-gefi", head!), { code: "integrity_failed" });
});

test("a crash leaves an attempt that recovery closes without repeating it", async (t) => {
  const w = world(t);
  const plan = w.plan();
  const caller = { principal: { kind: "agent" as const, id: "demo-gefi-agent" }, task: "task-one", session: "s" };
  const admit = (request: Record<string, unknown>) => w.ledger.admit(caller, request as never, (p, ref) => w.references.resolve(p, ref), plan);
  const handle = w.profile().vault[1]!.handle;
  const first = admit(w.change(plan, w.approve(plan)));
  assert.deepEqual(w.ledger.recover(), { cancelled: 0, unknown: 0, failed: 0 }, "it may still be running");
  w.now += 10;
  assert.deepEqual(w.ledger.recover(), { cancelled: 1, unknown: 0, failed: 0 });
  const second = admit(w.change(plan, w.approve(plan)));
  w.ledger.dispatch(second.attempt, 1, handle, plan.base_state_digest);
  w.now += 10;
  w.ledger.engageHalt();
  assert.deepEqual(w.ledger.recover(), { cancelled: 0, unknown: 1, failed: 0 }, "also while halted");
  assert.equal(w.ledger.stateOf(first.attempt), "cancelled");
  assert.throws(() => w.ledger.finish(second.attempt, "succeeded"), { code: "attempt_unknown" }, "a late answer changes nothing");
  assert.deepEqual([...gaps(w.ledger), ...disagreements(w.ledger)], []);
  assert.deepEqual(trace(w.events(), second.attempt).map((e) => [e.event, e.outcome]), [["admitted", "allowed"], ["dispatched", "allowed"], ["finished", "unknown"], ["finished", "denied"]]);
});

test("evidence expires, and its digest stays", async (t) => {
  const w = world(t);
  await w.send(w.read());
  const id = w.events().at(-1)!.response_digest!;
  assert.equal(w.ledger.journal.evidence("demo-gefi", id, w.now).state, "present");
  assert.equal(w.ledger.journal.evidence("demo-two", id, w.now).state, "unknown", "another project's chain does not serve it");
  w.now += 31 * 86_400;
  assert.equal(w.ledger.journal.evidence("demo-gefi", id, w.now).state, "expired", "also before the purge");
  assert.equal(w.ledger.purgeEvidence(), 1);
  assert.equal(w.ledger.journal.evidence("demo-gefi", id, w.now).state, "expired");
  w.ledger.journal.verify("demo-gefi");
});

test("nothing runs when its record cannot be written", async (t) => {
  const w = world(t);
  const other = new DatabaseSync(w.ledger.path);
  other.exec("CREATE TRIGGER full BEFORE INSERT ON audit BEGIN SELECT RAISE(ABORT, 'disk full'); END");
  other.close();
  const r = await w.send(w.read());
  assert.deepEqual([r.status, r.reason], ["denied", "internal"]);
  assert.equal(w.provider.touched, 0);
});

test("withdrawals are signed, spelt correctly, final and possible during a halt", (t) => {
  const w = world(t);
  assert.throws(() => w.ledger.withdraw(sign("issuer", withdrawal("principal", "x").body)), { code: "signer_role_denied" });
  for (const [node, id] of [["credential", "vault://demo-gefi/dev/reader"], ["principal", "Demo Agent"], ["profile", "demo-gefi"]] as const)
    assert.throws(() => w.ledger.withdraw(withdrawal(node, id)), { code: /identifier_malformed/ });
  w.ledger.engageHalt();
  w.ledger.withdraw(withdrawal("credential", "vault://demo-gefi/dev/reader#3"));
  assert.equal(w.ledger.lowestUsable("vault://demo-gefi/dev/reader"), 4);
  assert.equal(w.ledger.lowestUsable("vault://demo-gefi/dev/reader-two"), 1);
  const seq = w.ledger.status().halt_seq;
  const old = { contract: "gefi.cloudflare.halt-release.v1", halt_seq: seq - 1 };
  assert.throws(() => w.ledger.releaseHalt(sign("operator", old)), { code: "halt_release_invalid" });
  assert.throws(() => w.ledger.releaseHalt(sign("operator", { contract: "gefi.model.halt-release.v1", halt_seq: seq })), { code: "halt_release_invalid" });
});

test("a restore looks at its own result, and keeps nothing if the halt, the epoch or a withdrawal is not in it", (t) => {
  const w = world(t);
  const register = new Register(join(w.dir, "register.jsonl"), null, w.clock);
  register.note("epoch", String(w.ledger.status().epoch));
  const noted = backUp(w.ledger, join(w.dir, "backup"), register.entries(), w.now);
  new OperatorActions(w.ledger, register).withdraw(withdrawal("principal", "demo-two-agent"));
  const target = join(w.dir, "restored.sqlite");
  const again = () => restore(join(w.dir, "backup"), noted, target, register.entries(), w.keyring, w.clock);
  /** A fault in the ledger itself, which no request can cause: it says that it did something, and did not. */
  const faults: [string, () => { mock: { restore(): void } }][] = [
    ["it is not halted", () => { const { status } = Ledger.prototype; return t.mock.method(Ledger.prototype, "status", function (this: Ledger) { return { ...status.call(this), halted: false }; }); }],
    ["its epoch is older than the backup", () => { const { status } = Ledger.prototype; return t.mock.method(Ledger.prototype, "status", function (this: Ledger) { return { ...status.call(this), epoch: 0 }; }); }],
    ["a withdrawal was not applied", () => t.mock.method(Ledger.prototype, "block", () => 1)],
  ];
  for (const [name, inject] of faults) {
    const fault = inject();
    try {
      assert.throws(again, { code: "backup_invalid" }, name);
    } finally {
      fault.mock.restore();
    }
    assert.ok(!existsSync(target) && !existsSync(`${target}.restoring`), name);
  }
  assert.equal(again().withdrawals_replayed, 1);
});
