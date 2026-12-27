/** Reservations and steps, asked at the ledger itself and past every earlier check. integration: mock */
import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { digest } from "../../policy/canonical.ts";
import type { ChangeRequest, StepPlan } from "../../policy/documents.ts";
import type { Caller, SentStep } from "../../policy/ledger.ts";
import { DEPLOYMENT } from "../../policy/state.ts";
import { type Member, Releases } from "./release.ts";
import { sign } from "./world.ts";

function start(t: TestContext): Releases {
  const x = new Releases();
  t.after(x.close);
  return x;
}
const caller = (id = "demo-gefi-agent"): Caller => ({ principal: { kind: "agent", id }, task: "task-one", session: "s" });
const admit = (x: Releases, m: { plan: unknown; approval: unknown }) => x.w.ledger.admit(caller(), x.w.change(m.plan as never, m.approval as never) as never, (p, ref) => x.w.references.resolve(p, ref), m.plan as never);
const send = (x: Releases, attempt: string, m: Member, step = 0, edit: Partial<SentStep> = {}) => {
  const { grant } = x.w.ledger.stepsOf(digest(m.plan))[step]!;
  return x.w.ledger.sendStep(attempt, 1, x.w.profile().vault[1]!.handle, { operation: grant.operation, observed: grant.before_digest, bodies: grant.body_digest === null ? [] : [grant.body_digest], result: null, newest: null, beside: null, ...edit });
};

test("a reservation checks the operation, the caller and the place of every part", (t) => {
  const x = start(t);
  const m = x.single([100]);
  const reserve = (request: Partial<ChangeRequest> = {}, plan: Partial<StepPlan> = {}, who = caller()) => () =>
    x.w.ledger.reserveRelease(who, "demo-gefi", "dev", [{ request: { ...(x.w.change(m.plan as never, m.approval as never) as unknown as ChangeRequest), ...request }, plan: { ...m.plan, ...plan } as StepPlan }], (p, ref) => x.w.references.resolve(p, ref), () => m.plan.base_state_digest);
  assert.throws(reserve({}, { kind: "queue" }), { code: "operation_unregistered" }, "nobody deploys a queue");
  assert.throws(reserve({}, { operation: "inspect" } as never), { code: "operation_unregistered" }, "a read is no release");
  assert.throws(reserve({ profile: "demo-two" }), { code: "operation_unregistered" });
  assert.throws(reserve({ environment: "staging" }), { code: "operation_unregistered" });
  assert.throws(reserve({}, {}, caller("demo-gefi-auditor")), { code: "operation_denied" }, "it may only read");
  assert.throws(reserve({}, {}, caller("demo-two-agent")), { code: "profile_unknown" });
  reserve()();
  assert.throws(reserve(), { code: "approval_consumed" });

  const y = start(t);
  const other = y.single([100]);
  y.w.withdraw("principal", "demo-gefi-agent");
  assert.throws(() => y.w.ledger.reserveRelease(caller(), "demo-gefi", "dev", [{ request: y.w.change(other.plan as never, other.approval as never) as unknown as ChangeRequest, plan: other.plan }], (p, ref) => y.w.references.resolve(p, ref), () => other.plan.base_state_digest), { code: "principal_revoked" });
});

test("a step belongs to a running attempt of a release", (t) => {
  const x = start(t);
  const old = x.w.plan({}, "worker-b");
  const plain = admit(x, { plan: old, approval: x.w.approve(old) }).attempt;
  const m = x.single([50, 100]);
  assert.throws(() => x.w.ledger.sendStep(plain, 1, x.w.profile().vault[1]!.handle, { operation: DEPLOYMENT, observed: "", bodies: [], result: null, newest: null, beside: null }), { code: "attempt_unknown" }, "a change without steps has none");
  x.w.ledger.finish(plain, "cancelled");

  const { attempt } = admit(x, m);
  const id = digest(m.plan);
  assert.throws(() => x.w.ledger.closeStep(id, 0, "done"), { code: "attempt_unknown" }, "it was not sent");
  assert.throws(() => x.w.ledger.closeStep(id, 9, "done"), { code: "attempt_unknown" });
  assert.throws(() => x.w.ledger.closeStep(digest("invented"), 0, "done"), { code: "attempt_unknown" });
  assert.throws(() => x.w.ledger.releaseStatus(digest("invented")), { code: "attempt_unknown" });
  send(x, attempt, m);
  x.w.ledger.closeStep(id, 0, "done", "v");
  assert.throws(() => x.w.ledger.closeStep(id, 0, "failed"), { code: "attempt_unknown" }, "what is done stays done");
  x.w.ledger.finish(attempt, "succeeded");
  assert.throws(() => send(x, attempt, m, 1), { code: "attempt_unknown" }, "the attempt is over, and its release is not");
  assert.equal(x.w.ledger.releaseStatus(id).state, "open");
});

test("a release that still runs cannot be named as the one to repair", (t) => {
  const x = start(t);
  const m = x.single([50, 100]);
  const { attempt } = admit(x, m);
  const [plan] = x.release([x.draft("worker-a", "demo-gefi", "deploy", [100])], { recovers: m.plan.release.digest });
  assert.throws(() => admit(x, { plan, approval: x.approve(plan!) }), { code: "resource_busy" });
  const [beside] = x.release([x.draft("worker-b", "demo-gefi", "deploy", [100])], { recovers: m.plan.release.digest });
  assert.throws(() => admit(x, { plan: beside, approval: x.approve(beside!) }), { code: "environment_busy" });
  // Also between two of its steps, when no attempt is at work.
  send(x, attempt, m);
  x.w.ledger.closeStep(digest(m.plan), 0, "done", "v");
  x.w.ledger.finish(attempt, "succeeded");
  for (const p of [plan, beside]) assert.throws(() => admit(x, { plan: p, approval: x.approve(p!) }), { code: "environment_busy" });
  assert.equal(x.w.ledger.releaseStatus(digest(m.plan)).state, "open");
});

test("an attempt moves only forward: each call works in its own states and in no other", async (t) => {
  const x = start(t);
  const { w } = x;
  const { ledger } = w;
  const handle = w.profile().vault[1]!.handle;
  const plan = w.plan({}, "worker-b");
  const resolve = (attempt: string): void => ledger.resolve(sign("operator", { contract: "gefi.cloudflare.resolution.v1", attempt, finding: "applied" }));
  const plain = (state: string): string => {
    const { attempt } = admit(x, { plan, approval: w.approve(plan) });
    if (state !== "reserved") ledger.dispatch(attempt, 1, handle, plan.base_state_digest);
    if (state === "unknown" || state === "succeeded") ledger.finish(attempt, state);
    return attempt;
  };
  const calls: Record<string, [works: string, call: (attempt: string) => unknown]> = {
    dispatch: ["reserved", (a) => ledger.dispatch(a, 1, handle, plan.base_state_digest)],
    reconcilable: ["unknown", (a) => ledger.reconcilable(a)],
    reconcile: ["unknown", (a) => ledger.reconcile(a, plan.desired_state_digest)],
    resolve: ["unknown", resolve],
    "still authorized to prepare": ["reserved", (a) => { const why = ledger.stillAuthorized(a, null); if (why) throw Object.assign(new Error(why), { code: why }); }],
    "still authorized to send": ["dispatched", (a) => { const why = ledger.stillAuthorized(a, handle, 1); if (why) throw Object.assign(new Error(why), { code: why }); }],
  };
  for (const state of ["reserved", "dispatched", "unknown", "succeeded"]) {
    const attempt = plain(state);
    // Late enough that an unknown effect may be looked up, and early enough for the plan.
    w.now += 120;
    for (const [name, [works, call]] of Object.entries(calls)) if (works !== state) assert.throws(() => call(attempt), { code: "attempt_unknown" }, `${name} while ${state}`);
    assert.equal(ledger.stateOf(attempt), state, "a refused call changes nothing");
    if (state !== "succeeded") {
      if (state === "reserved") ledger.finish(attempt, "cancelled");
      else if (state === "dispatched") ledger.finish(attempt, "succeeded");
      else {
        // A look that settles steps has nothing to say about a change without them.
        assert.equal(ledger.settleUnknown(plan.resource_key, () => ({ state: plan.desired_state_digest, newest: null, beside: null })), null);
        ledger.reconcilable(attempt);
        assert.equal(ledger.reconcile(attempt, plan.desired_state_digest), "applied");
      }
    }
  }
  assert.throws(() => ledger.stateOf("00000000-0000-4000-8000-000000000000"), { code: "attempt_unknown" });

  // What belongs to plans without steps cannot be used to get around the steps of a release.
  const m = x.single([100]);
  const { attempt } = admit(x, m);
  assert.throws(() => ledger.dispatch(attempt, 1, handle, m.plan.base_state_digest), { code: "attempt_unknown" });
  send(x, attempt, m);
  ledger.finish(attempt, "succeeded");
  assert.equal(ledger.stateOf(attempt), "unknown", "its step has no known result, whatever the caller says");
  w.now += 120;
  assert.throws(() => ledger.reconcilable(attempt), { code: "attempt_unknown" });
  assert.throws(() => ledger.reconcile(attempt, m.plan.desired_state_digest), { code: "attempt_unknown" });
  assert.equal(ledger.stateOf(attempt), "unknown");
  assert.throws(() => ledger.stopRelease(caller(), digest("invented")), { code: "attempt_unknown" });
});

test("an operator's finding is not overwritten by a look that began before it", (t) => {
  const x = start(t);
  const m = x.single([100]);
  const { ledger } = x.w;
  const { attempt } = admit(x, m);
  send(x, attempt, m);
  ledger.closeStep(digest(m.plan), 0, "done", "v");
  send(x, attempt, m, 1);
  ledger.finish(attempt, "unknown");
  x.w.now += 200;
  const { grant } = ledger.stepsOf(digest(m.plan))[1]!;
  // Another process of the host records the finding while this one is still looking.
  const look = () => {
    ledger.resolve(sign("operator", { contract: "gefi.cloudflare.resolution.v1", attempt, finding: "not_applied" }));
    return { state: grant.after_digest, newest: "n", beside: null };
  };
  assert.throws(() => ledger.settleUnknown(m.plan.resource_key, look), { code: "attempt_unknown" });
  assert.equal(ledger.stateOf(attempt), "failed");
  assert.equal(ledger.stepsOf(digest(m.plan))[1]!.state, "failed");
});
