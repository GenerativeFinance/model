/** Authorization of each step of a release, through Session A's connector. integration: mock */
import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { digest } from "../../policy/canonical.ts";
import { ok as answer } from "../../testing.ts";
import type { StepPlan } from "../../policy/documents.ts";
import { Ledger } from "../../policy/ledger.ts";
import { bodyDigest, DEPLOYMENT, jobRef, UPLOAD } from "../../policy/state.ts";
import { type Member, reason, releaseProfile, Releases, UPLOAD_BODY, why } from "./release.ts";
import { sign, uuid } from "./world.ts";

function start(t: TestContext, ...args: ConstructorParameters<typeof Releases>): Releases {
  const x = new Releases(...args);
  t.after(x.close);
  return x;
}

test("a gradual rollout runs step by step under one approval, and the last step ends it", async (t) => {
  const x = start(t);
  const m = x.single([10, 50, 100]);
  for (const [i, share] of [10, 50, 100].entries()) {
    const r = await x.step(m);
    assert.equal(why(r), "ok", JSON.stringify([r, x.w.events().slice(-6)], null, 1));
    assert.deepEqual(x.serving().map((s) => s.percent).at(-1), share);
    assert.deepEqual(x.states(m), ["done", ...[0, 1, 2].map((k) => (k <= i ? "done" : "pending"))]);
  }
  assert.deepEqual(x.cloud.effects.map((e) => e.operation), [UPLOAD, DEPLOYMENT, DEPLOYMENT, DEPLOYMENT]);
  assert.equal(x.w.ledger.releaseStatus(digest(m.plan)).state, "done");
  assert.equal(why(await x.step(m)), "approval_mismatch", "the approval is spent");
  assert.equal(x.cloud.effects.length, 4);
  x.w.ledger.journal.verify("demo-gefi");
});

const OLD = (x: Releases, alias = "worker-a") => x.serving(alias)[0]!.version;

test("a rollback restores the approved version, with its own approval, and nothing else does", async (t) => {
  const x = start(t);
  const m = x.single([100]);
  const old = OLD(x);
  assert.equal(why(await x.step(m)), "ok");
  const [plan] = x.release([x.draft("worker-a", "demo-gefi", "rollback", [100], old)]) as [StepPlan];
  assert.equal(why(await x.call("cf_rollback", x.input({ plan, approval: m.approval }))), "approval_mismatch", "the approval of the deployment");
  assert.equal(why(await x.step({ plan, approval: { approval_id: "approval-invented" } })), "approval_required");
  const approval = x.approve(plan);
  assert.equal(why(await x.step({ plan, approval }, { versionRef: x.serving()[0]!.version })), "approval_mismatch", "another version than the approved one");
  assert.equal(x.cloud.effects.length, 2);
  assert.equal(why(await x.step({ plan, approval })), "ok");
  assert.deepEqual(x.serving(), [{ version: old, percent: 100 }]);
});

test("several Workers are released only after all of it was reserved, and in their order", async (t) => {
  const x = start(t);
  const plans = x.release(["worker-a", "worker-b", "worker-c"].map((alias) => x.draft(alias, "demo-gefi", "deploy", [50, 100])));
  const members = plans.map((plan) => ({ plan, approval: x.approve(plan) }));
  const [a, b, c] = members as [Member, Member, Member];
  assert.equal(why(await x.step(a)), "policy_denied");
  assert.equal(reason(x.w), "release_not_reserved");
  const reserve = (parts = members, context = x.context()) => x.authority.reserveRelease(context, parts.map((m) => ({ plan: m.plan, approvalRef: m.approval.approval_id })));
  assert.throws(() => reserve(), { code: "observation_missing" });
  for (const alias of ["worker-a", "worker-b"]) assert.equal(why(await x.see(alias)), "ok");
  assert.throws(() => reserve(), { code: "observation_missing" }, "one target was not looked at");
  await x.see("worker-c");
  assert.throws(() => reserve([a, b]), { code: "release_mismatch" });
  assert.throws(() => reserve([b, a, c]), { code: "release_mismatch" });
  assert.throws(() => reserve([a, b, { ...c, approval: b.approval }]), { code: "approval_mismatch" });
  x.w.now += 121;
  assert.throws(() => reserve(), { code: "observation_missing" }, "what was seen is too old");
  for (const alias of ["worker-a", "worker-b", "worker-c"]) await x.see(alias);
  assert.equal(reserve(), a.plan.release.digest);
  assert.throws(() => reserve(), { code: "approval_consumed" });
  const usage = x.w.ledger.usage("demo-gefi", "dev").cost;
  assert.equal(usage, 3000);

  assert.equal(why(await x.step(b)), "policy_denied");
  assert.equal(reason(x.w), "dependency_incomplete");
  for (const m of [a, a, b, b, c, c]) assert.equal(why(await x.step(m)), "ok");
  assert.equal(x.cloud.effects.length, 9);
  assert.equal(x.w.ledger.releaseStatus(digest(a.plan)).state, "done");
  assert.equal(x.w.ledger.usage("demo-gefi", "dev").cost, 1800, "what no step may cost is given back");
});

/** A release of two Workers that is reserved and has done its first step. */
async function under(t: TestContext, steps = 1) {
  const x = start(t);
  const plans = x.release(["worker-a", "worker-b"].map((alias) => x.draft(alias, "demo-gefi", "deploy", [50, 100])));
  const [a, b] = plans.map((plan) => ({ plan, approval: x.approve(plan) })) as [Member, Member];
  const old = OLD(x);
  for (const alias of ["worker-a", "worker-b"]) await x.see(alias);
  x.authority.reserveRelease(x.context(), [a, b].map((m) => ({ plan: m.plan, approvalRef: m.approval.approval_id })));
  for (let i = 0; i < steps; i++) assert.equal(why(await x.step(a)), "ok");
  return { x, a, b, old, sent: x.cloud.effects.length };
}

test("what ends one part of a release ends all of it", async (t) => {
  const renew = (x: Releases) => { x.w.ledger.engageHalt(); x.w.release(); for (const p of x.w.profiles.values()) x.w.ledger.activateProfile(sign("issuer", p)); };
  const cases: [string, (x: Releases, a: Member, b: Member) => unknown][] = [
    ["the other approval is withdrawn", (x, _a, b) => x.w.withdraw("approval", digest(b.approval))],
    ["its own approval is withdrawn", (x, a) => x.w.withdraw("approval", digest(a.approval))],
    ["the approvals run out", (x) => (x.w.now += 900)],
    ["the reviewer is withdrawn", (x) => x.w.withdraw("principal", "reviewer-one")],
    ["the caller is withdrawn", (x) => x.w.withdraw("principal", "demo-gefi-agent")],
    ["a halt that is over again", renew],
    ["a new profile", (x) => x.w.ledger.activateProfile(sign("issuer", releaseProfile("demo-gefi", "dev", (p) => void (p.version = 2))))],
    ["the caller stops it", async (x, _a, b) => assert.equal(why(await x.call("cf_job", { jobRef: jobRef(digest(b.plan)), action: "stop" })), "ok")],
  ];
  for (const [name, end] of cases)
    for (const steps of [0, 1, 2]) {
      const { x, a, b, sent } = await under(t, steps);
      await end(x, a, b);
      for (const m of [a, b]) {
        let r: string;
        try { r = why(await x.step(m)); } catch (e) { r = (e as { code: string }).code; } // The host gives no context to someone withdrawn.
        assert.notEqual(r, "ok", `${name} after ${steps}`);
      }
      assert.equal(x.cloud.effects.length, sent, name);
    }
});

test("a refused step stops the release, and only a release that repairs it gets the environment", async (t) => {
  const { x, a, b, old } = await under(t);
  x.cloud.fault = (r) => (r.operationId === DEPLOYMENT ? { status: 422, headers: {}, body: (async function* () {})() } : undefined);
  assert.equal(why(await x.step(a)), "provider_rejected");
  x.cloud.fault = null;
  const status = x.w.ledger.releaseStatus(digest(a.plan));
  assert.equal(status.state, "held", "half of the traffic is on the new version");
  assert.equal(why(await x.step(a)), "policy_denied");
  assert.equal(why(await x.step(b)), "policy_denied");
  assert.equal(reason(x.w), "release_stopped");

  const other = x.single([100], "worker-c");
  assert.equal(why(await x.step(other)), "policy_denied");
  assert.equal(reason(x.w), "environment_busy");
  const back = (more: Partial<StepPlan>, alias = "worker-a", to = old) => { const [plan] = x.release([x.draft(alias, "demo-gefi", "rollback", [100], to)], more) as [StepPlan]; return { plan, approval: x.approve(plan) }; };
  assert.equal(why(await x.step(back({}))), "policy_denied");
  assert.equal(reason(x.w), "environment_busy", "a rollback that does not say what it repairs");
  assert.equal(why(await x.step(back({ recovers: digest("another") }))), "policy_denied");
  assert.equal(reason(x.w), "recovery_incomplete");
  const wrong = x.release([x.draft("worker-b", "demo-gefi", "deploy", [100])], { recovers: a.plan.release.digest })[0]!;
  assert.equal(why(await x.step({ plan: wrong, approval: x.approve(wrong) })), "policy_denied");
  assert.equal(reason(x.w), "recovery_incomplete", "it leaves the first Worker as it is");
  assert.equal(why(await x.step(back({ recovers: a.plan.release.digest }))), "ok");
  assert.deepEqual(x.serving(), [{ version: old, percent: 100 }]);
  assert.equal(x.w.ledger.releaseStatus(digest(a.plan)).state, "recovered");
  assert.equal(why(await x.step(other)), "ok", "the environment is free again");
});

test("a stopped release that changed nothing leaves the environment free, and an operator can close one that did", async (t) => {
  for (const steps of [0, 1]) {
    const { x, a } = await under(t, steps);
    assert.equal(why(await x.call("cf_job", { jobRef: jobRef(digest(a.plan)), action: "stop" })), "ok");
    const other = x.single([100], "worker-c");
    if (steps === 1) {
      assert.equal(why(await x.step(other)), "policy_denied");
      x.close_release(a);
      assert.throws(() => x.close_release(a), { code: "attempt_unknown" });
    }
    assert.equal(why(await x.step(other)), "ok");
  }
});

test("a handler that does anything but the next approved step is stopped before it is sent", async (t) => {
  type H = Releases["handler"];
  const target = (scope: Parameters<H>[0], x: Releases, alias: string) => scope.context.resources.find((r) => r.ref === x.w.ref(alias))!;
  const look = async (scope: Parameters<H>[0], to: Parameters<H>[2]) => digest((await scope.gateway.read("workers.deployments.list", { target: to })).value);
  const cases: [string, string, (x: Releases) => H][] = [
    ["another upload", "step_mismatch", (x) => (s, p, r) => x.run(s, p, r, 1, () => ({ metadata: { main_module: "other.js" }, files: [] }))],
    ["skips the upload", "step_mismatch", (x) => async (s, p, r) => {
      const observedDigest = p.base_state_digest;
      await s.gateway.read("workers.deployments.list", { target: r });
      await s.gateway.mutate(DEPLOYMENT, { target: r, observedDigest, body: { strategy: "percentage", versions: [{ version_id: x.cloud.serves(r.accountId, r.nativeId)[0]!.version_id, percentage: 100 }] } });
    }],
    ["does not read the state that is approved, but another one", "observation_missing", () => async (s, p, r) => {
      await s.gateway.read("workers.settings.get", { target: r });
      await s.gateway.mutate(UPLOAD, { target: r, observedDigest: p.base_state_digest, body: UPLOAD_BODY });
    }],
    ["reads the state of another Worker", "observation_missing", (x) => async (s, p, r) => {
      await look(s, target(s, x, "worker-b"));
      await s.gateway.mutate(UPLOAD, { target: r, observedDigest: p.base_state_digest, body: UPLOAD_BODY });
    }],
    ["states another state than it saw", "state_changed", () => async (s, _p, r) => {
      await s.gateway.mutate(UPLOAD, { target: r, observedDigest: await look(s, r), body: UPLOAD_BODY });
    }],
  ];
  for (const [name, expected, handler] of cases) {
    const x = start(t);
    const m = x.single();
    x.handler = handler(x);
    assert.notEqual(why(await x.step(m)), "ok", name);
    assert.equal(x.cloud.effects.length, 0, name);
    if (!["observation_missing", "state_changed"].includes(expected)) assert.equal(reason(x.w), expected, name);
    assert.equal(x.states(m)[0], "pending", `${name}: the step can still be done`);
    x.handler = (...args) => x.run(...args);
    assert.equal(why(await x.step(m)), "ok", `${name}: by a sound handler`);
  }
  // Between the steps: a share that nobody approved, or a version that is neither the old nor the new one.
  const bodies: [string, (body: any) => any][] = [
    ["everything at once", (b) => ({ ...b, versions: [{ ...b.versions[1], percentage: 100 }] })],
    ["a larger share", (b) => ({ ...b, versions: [{ ...b.versions[0], percentage: 10 }, { ...b.versions[1], percentage: 90 }] })],
    ["swapped shares", (b) => ({ ...b, versions: [{ ...b.versions[0], version_id: b.versions[1].version_id }, { ...b.versions[1], version_id: b.versions[0].version_id }] })],
    ["another version", (b) => ({ ...b, versions: [b.versions[0], { ...b.versions[1], version_id: uuid("another") }] })],
    ["a placeholder instead of the version", (b) => ({ ...b, versions: [b.versions[0], { ...b.versions[1], version_id: "$step:0" }] })],
    ["an extra field", (b) => ({ ...b, force: true })],
    ["an extra field in a version", (b) => ({ ...b, versions: b.versions.map((v: object) => ({ ...v, note: "x" })) })],
    ["another strategy", (b) => ({ ...b, strategy: "immediate" })],
    ["no versions", (b) => ({ strategy: b.strategy })],
  ];
  for (const [name, edit] of bodies) {
    const x = start(t);
    const m = x.single([50, 60, 100]);
    assert.equal(why(await x.step(m)), "ok");
    const sent = x.cloud.effects.length;
    x.handler = (s, p, r) => x.run(s, p, r, 1, (b, o) => (o === DEPLOYMENT ? edit(b) : b));
    assert.notEqual(why(await x.step(m)), "ok", name);
    assert.equal(x.cloud.effects.length, sent, name);
    // Session A refuses some of these before this policy is asked.
    assert.ok([null, "step_mismatch"].includes(reason(x.w)), name);
  }
});

test("a plan whose steps are not a rollout or a rollback is refused, although a person approved it", async (t) => {
  const edits: [string, (p: any) => void][] = [
    ["steps in another order", (p) => p.steps.reverse()],
    ["no upload", (p) => { p.steps.shift(); }],
    ["two uploads", (p) => p.steps.splice(1, 0, p.steps[0])],
    ["a deletion among them", (p) => { p.steps[1].operation = "workers.scripts.delete"; }],
    ["a last step below everything", (p) => { p.desired_state_digest = p.steps.pop().state_digest; }],
    ["a gap in the chain", (p) => { p.steps[2].state_digest = digest("elsewhere"); }],
    ["another first state", (p) => { p.base_state_digest = digest("elsewhere"); }],
    ["another end", (p) => { p.desired_state_digest = digest("elsewhere"); }],
    ["a body that is not its traffic", (p) => { p.steps[1].body_digest = digest("elsewhere"); }],
    ["an unknown version beside it", (p) => { p.steps[1].traffic[0].version = `ref_${"0".repeat(40)}`; }],
    ["steps that cost more than the plan", (p) => { p.steps[1].max_cost_microusd = 900; }],
    ["a version to restore", (p) => { p.version_ref = `ref_${"0".repeat(40)}`; }],
    ["a dependency on itself", (p) => { p.release.depends_on = [0]; }],
    ["another resource in its release", (p) => { p.release.resource_keys = [digest("elsewhere")]; }],
  ];
  for (const [name, edit] of edits) {
    const x = start(t);
    const plan = structuredClone(x.draft("worker-a", "demo-gefi", "deploy", [10, 100])) as any;
    edit(plan);
    x.stored(plan);
    assert.equal(why(await x.step({ plan, approval: x.approve(plan) })), "policy_denied", name);
    assert.equal(reason(x.w), "steps_invalid", name);
    assert.equal(x.cloud.requests.length, 0, name);
  }
  // A plan that names no steps is for dev only.
  const x = start(t, [releaseProfile("demo-gefi", "staging")], "staging");
  const plan = x.w.plan({}, "worker-a", "demo-gefi", "staging");
  assert.equal(why(await x.call("cf_deploy", x.input({ plan: plan as never, approval: x.w.approve(plan) }))), "policy_denied");
  assert.equal(why(await x.step(x.single([100]))), "ok");
});

test("a lost answer is never sent again, and the next look settles it", async (t) => {
  for (const applied of [true, false]) {
    const x = start(t);
    const m = x.single([10, 100]);
    await x.step(m);
    x.cloud.fault = (r, apply) => { if (r.operationId !== DEPLOYMENT) return undefined; if (applied) apply(); throw new Error("connection lost"); };
    assert.equal(why(await x.step(m)), "mutation_outcome_unknown");
    x.cloud.fault = null;
    const sent = x.cloud.effects.length;
    assert.deepEqual(x.states(m), ["done", "done", "unknown"]);
    // Also after a restart, and whatever is tried.
    x.build(new Ledger(x.w.ledger.path, x.w.keyring, x.w.clock));
    assert.equal(why(await x.step(m)), "policy_denied");
    await x.see("worker-a");
    assert.deepEqual(x.states(m), ["done", "done", "unknown"], "the provider may still be working on it");
    x.w.now += 66;
    await x.see("worker-a", "demo-two");
    assert.equal(x.states(m)[2], "unknown", "another project's Worker says nothing");
    assert.equal(why(await x.see("worker-a")), "ok");
    assert.equal(x.states(m)[2], applied ? "done" : "failed");
    assert.equal(x.w.ledger.releaseStatus(digest(m.plan)).state, applied ? "done" : "held");
    assert.notEqual(why(await x.step(m)), "ok");
    assert.equal(x.cloud.effects.length, sent);
    x.w.ledger.journal.verify("demo-gefi");
  }
});

test("an upload without an answer needs a person, and ends the release", async (t) => {
  const x = start(t);
  const m = x.single();
  x.cloud.fault = (r, apply) => { if (r.operationId !== UPLOAD) return undefined; apply(); throw new Error("connection lost"); };
  assert.equal(why(await x.step(m)), "mutation_outcome_unknown");
  x.cloud.fault = null;
  x.w.now += 66;
  await x.see("worker-a");
  assert.equal(x.states(m)[0], "unknown");
  x.operator("gefi.cloudflare.resolution.v1", { attempt: x.w.ledger.unresolved()[0]!.attempt, finding: "applied" });
  assert.equal(x.w.ledger.releaseStatus(digest(m.plan)).state, "stopped");
  assert.equal(why(await x.step(m)), "policy_denied");
  assert.equal(x.cloud.effects.length, 1);
});

test("a deployment that the provider reports as done, but that does not show, is unknown", async (t) => {
  const x = start(t);
  const m = x.single([100]);
  x.cloud.fault = (r) => (r.operationId === DEPLOYMENT ? answer({ id: "x" }) : undefined);
  assert.equal(why(await x.step(m)), "mutation_outcome_unknown");
  assert.deepEqual(x.states(m), ["done", "unknown"]);
  const outcome = x.w.events().filter((e) => e.event === "connector_outcome").at(-1)!;
  assert.equal(outcome.outcome, "unknown", "the record does not repeat what the handler believed");
});

test("a state that somebody else changed stops the next step", async (t) => {
  const x = start(t);
  const m = x.single([10, 100]);
  await x.step(m);
  const { account, resource } = x.worker();
  x.cloud.worker(account, resource.id, [{ version_id: uuid("theirs"), percentage: 100 }]);
  const sent = x.cloud.effects.length;
  assert.equal(why(await x.step(m)), "source_changed");
  assert.equal(x.cloud.effects.length, sent);
});

test("many calls at once do each step once", async (t) => {
  const x = start(t);
  const m = x.single([10, 50, 100]);
  for (let round = 0; round < 6; round++) await Promise.all(Array.from({ length: 6 }, () => x.step(m)));
  assert.deepEqual(x.cloud.effects.map((e) => e.operation), [UPLOAD, DEPLOYMENT, DEPLOYMENT, DEPLOYMENT]);
  assert.deepEqual(x.states(m), ["done", "done", "done", "done"]);
  // Two releases for one environment, at the same time.
  const [one, two] = [x.single([100], "worker-b"), x.single([100], "worker-c")];
  const both = await Promise.all([x.step(one), x.step(two)]);
  assert.deepEqual(both.map(why).sort(), ["ok", "policy_denied"]);
});

test("a call that dies between its steps leaves the rest to the next one", async (t) => {
  const x = start(t);
  const m = x.single([10, 100]);
  // The process ends after a step was recorded as sent, before the provider answered.
  x.cloud.fault = (r) => (r.operationId === DEPLOYMENT ? new Promise(() => undefined) : undefined);
  const gone = x.call("cf_deploy", { ...x.input(m), deadlineMs: 300 });
  await new Promise((resolve) => setTimeout(resolve, 100));
  const file = `${x.w.dir}/after.sqlite`;
  x.w.ledger.copyTo(file);
  assert.equal(why(await gone), "mutation_outcome_unknown");
  x.w.ledger.close();
  x.cloud.fault = null;
  x.build(new Ledger(file, x.w.keyring, x.w.clock));
  assert.deepEqual(x.states(m), ["done", "sent", "pending"]);
  assert.notEqual(why(await x.step(m)), "ok");
  x.w.now += 10;
  assert.equal(x.w.ledger.recover().unknown, 1);
  assert.deepEqual(x.states(m), ["done", "unknown", "pending"]);
  assert.notEqual(why(await x.step(m)), "ok");
  assert.equal(x.cloud.effects.length, 1, "nothing is sent again");
  x.w.now += 66;
  await x.see("worker-a");
  assert.deepEqual(x.states(m), ["done", "failed", "pending"]);
});

test("a change of one resource with one step works the same way", async (t) => {
  const x = start(t);
  const { ref, key, resource, profile } = x.worker("queue-a");
  const body = { settings: { usage_model: "standard" } };
  const make = (base: string): StepPlan => x.stored({
    ...x.draft("worker-a", "demo-gefi", "deploy", [100]), operation: "update", kind: "queue", ref, resource_key: key, artifact_digest: null, base_state_digest: base, desired_state_digest: digest("after"),
    profile_digest: digest(profile), release: { digest: digest(["queue", base]), position: 0, resource_keys: [key], depends_on: [] },
    steps: [{ operation: "queues.edit", state_digest: base, body_digest: bodyDigest(body), traffic: null, max_cost_microusd: 0 }],
  });
  const stale = make(digest("older"));
  assert.equal(why(await x.step({ plan: stale, approval: x.approve(stale) })), "source_changed");
  await x.call("cf_job", { jobRef: jobRef(digest(stale)), action: "stop" });
  const plan = make(digest({ id: resource.id, compatibility_date: "2025-12-01", bindings: [] }));
  const m = { plan, approval: x.approve(plan) };
  x.handler = (s, p, r) => x.run(s, p, r, 1, () => ({ settings: { usage_model: "other" } }));
  assert.notEqual(why(await x.step(m)), "ok");
  assert.equal(x.cloud.effects.length, 0);
  x.handler = (...args) => x.run(...args);
  assert.equal(why(await x.step(m)), "ok");
  assert.equal(x.cloud.effects.length, 1);
});

test("a finished release can be named as the one that is repaired, but only the newest, and for its own resource", async (t) => {
  const x = start(t);
  const old = OLD(x);
  const [first, second] = [x.single([100], "worker-b"), x.single([100])];
  for (const m of [first, second]) assert.equal(why(await x.step(m)), "ok");
  const back = (recovers: string, alias = "worker-a", to = old) => { const [plan] = x.release([x.draft(alias, "demo-gefi", "rollback", [100], to)], { recovers }) as [StepPlan]; return { plan, approval: x.approve(plan) }; };
  const [elsewhere] = x.release([x.draft("worker-c", "demo-gefi", "deploy", [100])], { recovers: second.plan.release.digest }) as [StepPlan];
  const other = { plan: elsewhere, approval: x.approve(elsewhere) };
  for (const [name, m] of [["an older one", back(first.plan.release.digest)], ["an invented one", back(digest("none"))], ["for another Worker", other]] as const) {
    assert.equal(why(await x.step(m)), "policy_denied", name);
    assert.equal(reason(x.w), "recovery_incomplete", name);
  }
  const m = back(second.plan.release.digest);
  assert.equal(why(await x.step({ plan: m.plan, approval: second.approval })), "approval_mismatch", "naming it is no approval");
  assert.equal(why(await x.step(m)), "ok");
  assert.deepEqual(x.serving(), [{ version: old, percent: 100 }]);
});
