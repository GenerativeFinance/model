/** What the ledger itself refuses, asked directly. Later checks would stop most of this as well. integration: mock */
import assert from "node:assert/strict";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { canonical, digest, type Json } from "../../policy/canonical.ts";
import type { Approval, Plan, Request, SimplePlan } from "../../policy/documents.ts";
import type { Caller } from "../../policy/ledger.ts";
import { seconds, stamp } from "../../policy/shape.ts";
import { NOW, profileOf, sign, World } from "./world.ts";

function world(t: TestContext): World {
  const w = new World();
  t.after(() => w.close());
  return w;
}
const release = (halt_seq: number) => sign("operator", { contract: "gefi.cloudflare.halt-release.v1", halt_seq });

test("an approval is stored only when it fits the live profile and its own time", (t) => {
  const w = world(t);
  const good = w.approval(w.plan());
  const record = (edit: object) => () => w.ledger.recordApproval(sign("reviewer", { ...good, ...edit }));
  assert.throws(record({ principal: { ...good.principal, id: "reviewer-one" } }), { code: "reviewer_denied" }, "for the reviewer's own work");
  assert.throws(record({ profile_digest: "0".repeat(64) }), { code: "approval_mismatch" }, "of another profile");
  assert.throws(record({ issued_at: stamp(w.now + 1) }), { code: "approval_expired" }, "from the future");
  record({})();
});

test("the release of a halt works once, and an earlier one never ends a later halt", (t) => {
  const w = world(t);
  const first = w.ledger.engageHalt();
  w.ledger.releaseHalt(release(first));
  const { epoch } = w.ledger.status();
  assert.throws(() => w.ledger.releaseHalt(release(first)), { code: "halt_release_invalid" }, "nothing is halted");
  assert.equal(w.ledger.status().epoch, epoch, "and every approval keeps its epoch");
  assert.notEqual(w.ledger.engageHalt(), first);
  assert.throws(() => w.ledger.releaseHalt(release(first)), { code: "halt_release_invalid" });
  assert.equal(w.ledger.status().halted, true);
});

test("a profile that is not there, or that was edited in the file, authorizes nothing", (t) => {
  const w = world(t);
  const good = w.approval(w.plan());
  assert.throws(() => w.ledger.recordApproval(sign("reviewer", { ...good, environment: "staging" })), { code: "profile_unknown" });
  const file = new DatabaseSync(join(w.dir, "authority.sqlite"));
  file.exec("UPDATE profiles SET body = replace(body, '\"calls_per_day\":1000000', '\"calls_per_day\":999999')");
  file.close();
  assert.throws(() => w.ledger.recordApproval(sign("reviewer", good)), { code: "integrity_failed" });
});

test("a plan store that answers with another plan changes nothing", async (t) => {
  const w = world(t);
  const plan = w.plan();
  const approval = w.approve(plan);
  // The approval covers every field of this one except the wanted state.
  const other = { ...plan, desired_state_digest: "0".repeat(64) };
  const request = w.change(plan, approval);
  w.plans.set(digest(plan), other);
  assert.equal((await w.send(request)).reason, "plan_mismatch");
  assert.throws(() => w.ledger.admit({ principal: approval.principal, task: "task-one" } as Caller, request as unknown as Request, (p, ref) => w.references.resolve(p, ref), other), { code: "plan_mismatch" });
  assert.equal(w.provider.touched, 0);
});

test("every field that ties a plan and its approval to the request counts by itself", (t) => {
  const w = world(t);
  const plan = w.plan();
  const zero = "0".repeat(64);
  const caller = { principal: { kind: "agent", id: "demo-gefi-agent" }, task: "task-one" } as Caller;
  // The approval names the edited plan by its digest, so only the field itself is wrong. It is written past the first
  // check, because the second one must not rely on it.
  const file = new DatabaseSync(join(w.dir, "authority.sqlite"));
  t.after(() => file.close());
  const admit = (edited: Plan, edit: Partial<Approval> = {}, who = caller, request: object = {}, reviewer = "reviewer-one"): string => {
    const a = { ...w.approval(plan), plan_digest: digest(edited), ...edit };
    file.prepare("INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?, NULL)").run("demo-gefi", a.approval_id, a.nonce, digest(a), canonical(a as unknown as Json), reviewer);
    const r = { ...w.change(plan, a), plan_digest: digest(edited), ...request } as unknown as Request;
    try {
      w.ledger.admit(who, r, (p, ref) => w.references.resolve(p, ref), edited);
      return "ok";
    } catch (error) {
      return (error as { code: string }).code;
    }
  };
  for (const edit of [{ project: "demo-two" }, { environment: "staging" }, { profile_digest: zero }, { operation: "update" }, { kind: "queue" }, { ref: w.ref("frozen-a") }, { resource_key: w.plan({}, "queue-a").resource_key }] as Partial<SimplePlan>[])
    assert.equal(admit({ ...plan, ...edit } as Plan), "plan_mismatch", JSON.stringify(edit));
  for (const [edit, code] of [
    [{ principal: { kind: "agent", id: "demo-gefi-auditor" } }, "approval_mismatch"], [{ principal: { kind: "service", id: "demo-gefi-agent" } }, "approval_mismatch"], [{ task: "task-two" }, "approval_mismatch"], [{ project: "demo-two" }, "approval_mismatch"],
    [{ environment: "staging" }, "approval_mismatch"], [{ profile_digest: zero }, "approval_mismatch"], [{ operation: "update" }, "approval_mismatch"], [{ resource_key: zero }, "approval_mismatch"], [{ expected_state_digest: zero }, "approval_mismatch"],
    [{ plan_digest: zero }, "approval_mismatch"], [{ artifact_digest: zero }, "approval_mismatch"], [{ policy_epoch: 1 }, "epoch_stale"], [{ max_cost_microusd: 999 }, "cost_exceeded"], [{ issued_at: stamp(w.now + 1) }, "approval_expired"],
    [{ issued_at: stamp(w.now - 900), expires_at: stamp(w.now) }, "approval_expired"],
  ] as [Partial<Approval>, string][]) assert.equal(admit(plan, edit), code, JSON.stringify(edit));
  assert.equal(admit({ ...plan, created_at: stamp(w.now + 1) }), "plan_expired");
  assert.equal(admit({ ...plan, created_at: stamp(w.now - 60), expires_at: stamp(w.now) }), "plan_expired");
  assert.equal(admit({ ...plan, max_cost_microusd: 5001 }, { max_cost_microusd: 9000 }), "cost_exceeded");
  assert.equal(admit(plan, {}, caller, { approval_id: null }), "approval_required");
  assert.equal(admit(plan, {}, caller, { approval_id: "approval-invented" }), "approval_required");
  assert.equal(admit(plan, {}, caller, {}, "reviewer-two"), "reviewer_denied", "not listed in the profile");
  assert.equal(admit(plan, {}, caller, {}, "demo-gefi-agent"), "reviewer_denied", "the caller itself");
  assert.equal(admit(plan), "ok", "the unedited one is allowed");
  w.withdraw("principal", "reviewer-one");
  assert.equal(admit(plan), "reviewer_denied", "a reviewer who was withdrawn");
});

test("an approval that was edited in the file is refused", async (t) => {
  const w = world(t);
  const plan = w.plan();
  const approval = w.approve(plan);
  const file = new DatabaseSync(join(w.dir, "authority.sqlite"));
  assert.throws(() => file.exec("UPDATE approvals SET body = '{}'"), /single use/, "the file refuses it by itself");
  for (const { name } of file.prepare("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'approvals'").all()) file.exec(`DROP TRIGGER ${String(name)}`);
  file.exec("UPDATE approvals SET body = replace(body, '\"max_cost_microusd\":1000', '\"max_cost_microusd\":2000')");
  file.close();
  assert.equal((await w.send(w.change(plan, approval))).reason, "integrity_failed");
  assert.equal(w.provider.touched, 0);
});

test("a profile works from its first second to the one before its last", (t) => {
  const w = world(t);
  const { not_before, expires_at } = w.profile();
  const code = (now: number): string => {
    w.now = now;
    try {
      w.ledger.recordApproval(sign("reviewer", w.approval(w.plan())));
      return "ok";
    } catch (error) {
      return (error as { code: string }).code;
    }
  };
  assert.equal(code(seconds(expires_at) - 1), "ok");
  assert.equal(code(seconds(expires_at)), "profile_expired");
  const early = profileOf("demo-gefi", "dev", (p) => { p.not_before = stamp(NOW + 10); });
  const v = new World([]);
  t.after(() => v.close());
  assert.throws(() => v.ledger.activateProfile(sign("issuer", early)), { code: "profile_expired" });
  assert.ok(not_before < expires_at);
});
