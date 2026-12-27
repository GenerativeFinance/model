/**
 * Every limit from both sides: the last value that is allowed, and the first one that is not. integration: mock
 *
 * A limit that moves by one is easy to write and hard to see. `tests/B/removals.ts` moves each of them.
 */
import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import type { HandlerScope } from "../../index.ts";
import { canonical, digest, MAX_DOCUMENT_BYTES, strictParse } from "../../policy/canonical.ts";
import { type ChangeRequest, MAX_APPROVAL_SECONDS, MAX_PLAN_SECONDS, parseApproval, parsePlan, type StepPlan } from "../../policy/documents.ts";
import type { Caller } from "../../policy/ledger.ts";
import { SETTLE_SECONDS } from "../../policy/ledger.ts";
import { closed, int, seconds, stamp, time } from "../../policy/shape.ts";
import { checkSteps, DEPLOYMENT } from "../../policy/state.ts";
import { Releases, why } from "./release.ts";
import { NOW, ok, profileOf, World } from "./world.ts";

const CALLER: Caller = { principal: { kind: "agent", id: "demo-gefi-agent" }, task: "task-one", session: "session-one" };
function start(t: TestContext): Releases {
  const x = new Releases();
  t.after(x.close);
  return x;
}
function world(t: TestContext, edit: Parameters<typeof profileOf>[2] = () => {}): World {
  const w = new World([profileOf("demo-gefi", "dev", edit)]);
  t.after(() => w.close());
  return w;
}
const admit = (w: World, plan: unknown, approval: unknown) => w.ledger.admit(CALLER, w.change(plan as never, approval as never) as unknown as ChangeRequest, (p, ref) => w.references.resolve(p, ref), plan as never);

test("the daily budget is used up to its last call and its last cent", (t) => {
  const w = world(t, (p) => void (p.budget = { calls_per_day: 5, cost_microusd_per_day: 1_500, cost_microusd_per_operation: 1_000 }));
  const [one, exact, over] = [1_000, 500, 501].map((max_cost_microusd) => w.plan({ max_cost_microusd }));
  const { attempt } = admit(w, one, w.approve(one!));
  w.ledger.dispatch(attempt, 1, w.profile().vault[1]!.handle, one!.base_state_digest);
  w.ledger.finish(attempt, "succeeded", { cost: 1_000 });
  assert.throws(() => admit(w, over, w.approve(over!)), { code: "budget_exhausted" });
  admit(w, exact, w.approve(exact!));
  assert.partialDeepStrictEqual(w.ledger.usage("demo-gefi", "dev", w.now), { calls: 2, cost: 1_500 });
  assert.throws(() => w.ledger.holdCalls("demo-gefi", "dev", 4), { code: "budget_exhausted" });
  w.ledger.holdCalls("demo-gefi", "dev", 3);
  assert.equal(w.ledger.usage("demo-gefi", "dev", w.now).calls, 5);
  assert.throws(() => w.ledger.permitted(CALLER, "demo-gefi", "dev"), { code: "budget_exhausted" });
});

test("a profile, a plan and an approval count from their first second to the one before their last", (t) => {
  const from = NOW;
  const w = world(t, (p) => { p.not_before = stamp(from); p.expires_at = stamp(from + 5_000); });
  const plan = w.plan({ expires_at: stamp(from + 4_000) });
  const approval = w.approve(plan, { expires_at: stamp(from + 900) });
  const { attempt } = admit(w, plan, approval);
  w.now = from + 899;
  assert.equal(w.ledger.stillAuthorized(attempt, null), null);
  w.now = from + 900;
  assert.equal(w.ledger.stillAuthorized(attempt, null), "approval_expired");
  w.now = from + 4_999;
  w.ledger.permitted(CALLER, "demo-gefi", "dev");
  w.now = from + 5_000;
  assert.throws(() => w.ledger.permitted(CALLER, "demo-gefi", "dev"), { code: "profile_expired" });
});

test("an unknown result may be looked up from the end of its settling time on", (t) => {
  const settled = NOW + 5 + SETTLE_SECONDS; // A request in these tests may take five seconds.
  const w = world(t);
  const plan = w.plan();
  const { attempt } = admit(w, plan, w.approve(plan));
  w.ledger.dispatch(attempt, 1, w.profile().vault[1]!.handle, plan.base_state_digest);
  w.ledger.finish(attempt, "unknown");
  w.now = settled - 1;
  assert.throws(() => w.ledger.reconcilable(attempt), { code: "settle_time_not_reached" });
  w.now = settled;
  w.ledger.reconcilable(attempt);

  const x = start(t);
  const { ledger } = x.w;
  const m = x.single([100]);
  const release = admit(x.w, m.plan, m.approval).attempt;
  const send = (): void => {
    const { grant } = ledger.stepsOf(digest(m.plan)).find((s) => s.state === "pending")!;
    ledger.sendStep(release, 1, x.w.profile().vault[1]!.handle, { operation: grant.operation, observed: grant.before_digest, bodies: [grant.body_digest!], result: null, newest: "old", beside: null });
  };
  send();
  ledger.closeStep(digest(m.plan), 0, "done", "v");
  send();
  ledger.finish(release, "unknown");
  const seen = () => ({ state: m.plan.desired_state_digest, newest: "new", beside: null });
  x.w.now = settled - 1;
  assert.equal(ledger.settleUnknown(m.plan.resource_key, seen), null);
  x.w.now = settled;
  assert.equal(ledger.settleUnknown(m.plan.resource_key, seen), "applied");
});

test("a look at a resource is good for its time and not a second longer", async (t) => {
  for (const [wait, works] of [[14, true], [15, false]] as const) {
    const x = start(t);
    const m = x.single([100]);
    x.handler = (scope, plan, target) => {
      const mutate = (...args: Parameters<HandlerScope["gateway"]["mutate"]>) => ((x.w.now += wait), scope.gateway.mutate(...args));
      const gateway = Object.create(scope.gateway, { mutate: { value: mutate }, read: { value: scope.gateway.read.bind(scope.gateway) } });
      return x.run({ ...scope, gateway }, plan, target, 1);
    };
    assert.equal(why(await x.step(m, { deadlineMs: 30_000 })) === "ok", works, `${wait} seconds`);
    assert.equal(x.cloud.effects.length > 0, works);
  }
  for (const [wait, works] of [[119, true], [120, false]] as const) {
    const x = start(t);
    const [plan] = x.release([x.draft("worker-a", "demo-gefi", "deploy", [100])]) as [StepPlan];
    const approval = x.approve(plan);
    await x.see("worker-a");
    x.w.now += wait;
    const reserve = () => x.authority.reserveRelease(x.context(), [{ plan, approvalRef: approval.approval_id }]);
    if (works) assert.equal(reserve(), plan.release.digest);
    else assert.throws(reserve, { code: "observation_missing" });
  }
});

test("the steps of a plan may cost what the plan may cost, and each one moves some traffic", (t) => {
  const x = start(t);
  const { resource } = x.worker();
  const plan = x.draft("worker-a", "demo-gefi", "deploy", [50, 100]);
  const cost = plan.steps.reduce((sum, s) => sum + s.max_cost_microusd, 0);
  assert.ok(cost > 0);
  checkSteps({ ...plan, max_cost_microusd: cost }, resource.id);
  assert.throws(() => checkSteps({ ...plan, max_cost_microusd: cost - 1 }, resource.id), { code: "steps_invalid" });
  assert.throws(() => checkSteps(x.draft("worker-a", "demo-gefi", "deploy", [50, 50, 100]), resource.id), { code: "steps_invalid" }, "a step that changes nothing");
  assert.ok(plan.steps.some((s) => s.operation === DEPLOYMENT));
});

test("a plan and an approval last as long as they may, and not longer", (t) => {
  const w = world(t);
  const from = w.now;
  const plan = (length: number) => parsePlan(JSON.parse(JSON.stringify(w.plan({ expires_at: stamp(from + length) }))));
  assert.equal(seconds(plan(MAX_PLAN_SECONDS).expires_at) - from, MAX_PLAN_SECONDS);
  plan(1);
  for (const length of [0, -1, MAX_PLAN_SECONDS + 1]) assert.throws(() => plan(length), { code: "plan_expired" }, String(length));
  const approval = (length: number) => parseApproval(w.approval(w.plan(), { expires_at: stamp(from + length) }) as never);
  approval(MAX_APPROVAL_SECONDS);
  approval(1);
  for (const length of [0, -1, MAX_APPROVAL_SECONDS + 1]) assert.throws(() => approval(length), { code: "approval_expired" }, String(length));
});

test("documents and replies may have their greatest size, and nothing above it", async (t) => {
  const nested = (depth: number): unknown => Array.from({ length: depth }).reduce<unknown>((inner) => [inner], 1);
  assert.equal(canonical(nested(64)).length, 129);
  assert.throws(() => canonical(nested(65)), { code: "document_malformed" });
  assert.throws(() => canonical(-0), { code: "document_malformed" });
  assert.throws(() => canonical({ a: [-0] }), { code: "document_malformed" });
  const text = (length: number): string => `"${"x".repeat(length - 2)}"`;
  assert.equal(strictParse(text(MAX_DOCUMENT_BYTES)), "x".repeat(MAX_DOCUMENT_BYTES - 2));
  assert.throws(() => strictParse(text(MAX_DOCUMENT_BYTES + 1)), { code: "document_malformed" });

  const w = world(t);
  // The size of `["…",null]` in bytes, not in characters.
  const reply = async (bytes: number) => {
    w.provider.reply = () => ok("é".repeat((bytes - 9) / 2) + ((bytes - 9) % 2 ? "x" : ""));
    return (await w.send(w.read())).status;
  };
  assert.equal(await reply(256 * 1024), "ok");
  assert.equal(await reply(256 * 1024 + 1), "failed");
});

test("only an object is an object", () => {
  const shape = closed({ a: int(0, 1) });
  assert.deepEqual({ ...shape({ a: 1 }) }, { a: 1 });
  const like = Object.assign(() => 0, { a: 1 });
  const wrong: unknown[] = [null, undefined, 1, "a", [1], Object.assign([], { a: 1 }), like, new Map([["a", 1]]), { a: 1, [Symbol("b")]: 1 }, { a: 1, b: 1 }, {}];
  for (const value of wrong) assert.throws(() => shape(value), { code: "document_malformed" }, String(typeof value));
  const nothing = closed({});
  for (const value of [null, 1, "", [], () => 0]) assert.throws(() => nothing(value), { code: "document_malformed" }, String(value));
});

test("a time is one text of one form, and every other way to write it is refused", () => {
  assert.equal(time("2026-01-01T00:00:00Z"), "2026-01-01T00:00:00Z");
  // The first is a real moment for JavaScript. The list would become the text inside it.
  const wrong: unknown[] = ["+010000-01-01T00:00:00Z", ["2026-01-01T00:00:00Z"], Date.parse("2026-01-01T00:00:00Z"), new Date(0), null];
  for (const value of wrong) assert.throws(() => time(value), { code: "document_malformed" }, String(value));
});
