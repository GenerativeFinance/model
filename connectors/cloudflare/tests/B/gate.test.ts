import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { digest } from "../../policy/canonical.ts";
import type { Profile } from "../../identity/profile.ts";
import { profileOf, NOW, ok, sign, WANTED, World } from "./world.ts";

function world(t: TestContext, profiles?: readonly Profile[]): World {
  const w = new World(profiles);
  t.after(() => w.close());
  return w;
}

test("a summary lookup of an owned Worker succeeds with one provider call and full records", async (t) => {
  const w = world(t);
  const p = w.profile();
  const queue = p.resources.find((r) => r.kind === "queue")!.id;
  w.provider.reply = () => ok({ state: "active", bindings: [{ name: "JOBS", type: "queue", queue }], env: { KEY: "x" } });
  const r = await w.send(w.read());
  assert.equal(r.status, "ok");
  assert.deepEqual(r.data, { state: "active", bindings: [{ name: "JOBS", type: "queue", queue: w.ref("queue-a") }] });
  assert.equal(r.redaction?.dropped, 1);
  assert.equal(r.trust, "untrusted_data");
  assert.equal(w.provider.calls.length, 1);
  assert.equal(w.provider.calls[0]!.id, p.resources[0]!.id);
  assert.deepEqual(w.events().slice(-3).map((e) => [e.event, e.outcome]), [["admitted", "allowed"], ["dispatched", "allowed"], ["finished", "succeeded"]]);
  const last = w.events().at(-1)!;
  assert.equal(w.ledger.journal.evidence("demo-gefi", last.response_digest!, w.now).state, "present");
  assert.ok(!JSON.stringify(r).includes(queue) && !JSON.stringify(w.events()).includes(p.account.id), "no provider ID leaves");
});

test("the three standard refusals reach nobody", async (t) => {
  const w = world(t);
  const foreign = await w.send(w.read({ ref: w.ref("worker-a", "demo-two") }));
  assert.equal(foreign.reason, "resource_unknown");
  const plan = w.plan();
  const own = { ...w.approval(plan), approval_id: "self-made" };
  for (const signer of ["stranger", "issuer", "operator"] as const) assert.throws(() => w.ledger.recordApproval(sign(signer, own)), { code: signer === "stranger" ? "signature_invalid" : "signer_role_denied" });
  assert.equal((await w.send(w.change(plan, own))).reason, "approval_required");
  assert.equal((await w.send({ ...w.change(plan, null), approval: own })).reason, "request_malformed");
  w.withdraw("profile", digest(w.profile()));
  assert.equal((await w.send(w.read())).reason, "profile_revoked");
  assert.equal(w.provider.touched, 0);
  assert.equal(w.verifications, 0);
});

test("an approved change runs once and its repeat returns the record", async (t) => {
  const w = world(t);
  const plan = w.plan();
  const request = w.change(plan, w.approve(plan));
  const first = await w.send(request);
  assert.equal(first.status, "ok");
  const again = await w.send({ ...request, request_id: w.read().request_id });
  assert.deepEqual([again.status, again.repeated, again.attempt], ["ok", true, first.attempt]);
  assert.equal((await w.send({ ...request, ref: w.ref("queue-a"), kind: "queue", operation: "update" })).reason, "idempotency_conflict");
  assert.equal((await w.send(w.change(plan, null, { approval_id: request.approval_id }))).reason, "approval_consumed");
  assert.equal(w.provider.calls.length, 1);
  assert.equal(w.provider.calls[0]!.desired_state_digest, WANTED);
});

test("a changed resource stops a change after its plan", async (t) => {
  const w = world(t);
  const plan = w.plan();
  w.provider.state.set(w.profile().resources[0]!.id, digest("someone else changed it"));
  const r = await w.send(w.change(plan, w.approve(plan)));
  assert.deepEqual([r.status, r.reason], ["denied", "state_changed"]);
  assert.equal(w.provider.calls.length, 0);
  assert.equal(w.ledger.usage("demo-gefi", "dev").cost, 0, "the reservation is returned");
});

test("a lost answer blocks the resource until the state is read back", async (t) => {
  const w = world(t);
  const id = w.profile().resources[0]!.id;
  for (const [seen, result] of [[WANTED, "applied"], [null, "not_applied"], [digest("other"), "unresolved"]] as const) {
    w.provider.state.delete(id);
    w.provider.reply = () => Promise.reject(new Error("socket closed"));
    const plan = w.plan();
    const request = w.change(plan, w.approve(plan));
    const r = await w.send(request);
    assert.equal(r.status, "unknown_effect");
    const calls = w.provider.calls.length;
    assert.equal((await w.send(request)).status, "unknown_effect");
    const second = w.plan({ max_cost_microusd: 999 });
    assert.equal((await w.send(w.change(second, w.approve(second)))).reason, "resource_busy");
    await assert.rejects(w.gate.reconcile(r.attempt!), { code: "settle_time_not_reached" });
    if (seen) w.provider.state.set(id, seen);
    w.now += 120;
    assert.equal(await w.gate.reconcile(r.attempt!), result);
    assert.equal(w.provider.calls.length, calls, "it never sends the change again");
    if (result === "unresolved") {
      const finding = { contract: "gefi.cloudflare.resolution.v1", attempt: r.attempt!, finding: "not_applied" };
      assert.throws(() => w.ledger.resolve(sign("reviewer", finding)), { code: "signer_role_denied" });
      w.ledger.resolve(sign("operator", finding));
    }
    assert.equal(w.ledger.unresolved().length, 0);
  }
});

test("a halt or a withdrawal during a call withholds the data", async (t) => {
  const w = world(t);
  const during: [string, () => void][] = [
    ["principal_revoked", () => w.withdraw("principal", "demo-gefi-agent")],
    ["credential_revoked", () => w.withdraw("credential", `${w.profile("demo-two").vault[0]!.handle}#1`)],
    ["halted", () => void w.ledger.engageHalt()],
  ];
  for (const [i, [reason, act]] of during.entries()) {
    const project = i === 1 ? "demo-two" : i === 2 ? "demo-three" : "demo-gefi";
    w.provider.reply = (_c, control) => {
      assert.equal(control.stillAuthorized(), null);
      act();
      assert.equal(control.stillAuthorized(), reason);
      return ok({ state: "private" });
    };
    const r = await w.send(w.read({}, project), w.context(project));
    assert.deepEqual([r.status, r.reason, r.data], ["withheld", reason, null]);
  }
});

test("a rotation or a halt between approval and dispatch stops the change", async (t) => {
  const w = world(t);
  let approval = w.approval(w.plan());
  for (const [act, reason] of [
    [() => w.withdraw("approval", digest(approval)), "approval_revoked"],
    [() => void (w.now += 901), "approval_expired"],
    [() => void w.ledger.engageHalt(), "halted"],
  ] as const) {
    const plan = w.plan();
    approval = w.approve(plan);
    w.provider.onObserve = act;
    const r = await w.send(w.change(plan, approval));
    w.provider.onObserve = null;
    assert.deepEqual([r.status, r.reason], ["denied", reason]);
  }
  assert.equal(w.provider.calls.length, 0);
});

test("a listing shows owned items only and its pages cannot be moved", async (t) => {
  const w = world(t);
  const [mine, other] = [w.profile(), w.profile("demo-two")];
  w.provider.reply = (c) => ok([{ id: mine.resources[0]!.id, state: "a" }, { id: other.resources[0]!.id, state: "b" }, { name: "worker-a" }], c.cursor === null ? "page-2" : null);
  const list = { operation: "list", ref: w.ref("acct-a") };
  const first = await w.send(w.read(list));
  assert.deepEqual(first.data, [{ ref: w.ref("worker-a"), state: "a" }]);
  const cursor = first.next_cursor!;
  assert.ok(!Buffer.from(cursor, "base64url").toString("latin1").includes("page-2"));
  const calls = w.provider.calls.length;
  const refused = [
    await w.send(w.read({ operation: "list", ref: w.ref("acct-a", "demo-two"), cursor }, "demo-two"), w.context("demo-two")),
    await w.send(w.read({ ...list, cursor }), w.context("demo-gefi", "auditor")),
    await w.send(w.read({ ...list, cursor }), w.context("demo-gefi", "agent", "task-one", "session-two")),
    await w.send(w.read({ ...list, kind: "queue", cursor })),
    await w.send(w.read({ ...list, cursor: (cursor[0] === "A" ? "B" : "A") + cursor.slice(1) })),
  ];
  assert.deepEqual(new Set(refused.map((r) => r.reason)), new Set(["cursor_invalid"]));
  assert.equal(w.provider.calls.length, calls);
  assert.equal((await w.send(w.read({ ...list, cursor }))).status, "ok");
  assert.equal(w.provider.calls.at(-1)!.cursor, "page-2");
  w.vault.rotate(mine.vault[0]!.handle);
  assert.equal((await w.send(w.read({ ...list, cursor }))).reason, "cursor_invalid");
});

test("production is read-only until its phase allows more", async (t) => {
  const w = world(t, [profileOf("demo-gefi", "prod"), profileOf("demo-gefi", "dev")]);
  assert.equal((await w.send(w.read({ environment: "prod", ref: w.ref("worker-a", "demo-gefi", "prod") }))).status, "ok");
  assert.equal((await w.send(w.read({ environment: "prod" }))).reason, "resource_unknown", "a dev reference means nothing in prod");
  const plan = w.plan({}, "worker-a", "demo-gefi", "prod");
  assert.equal((await w.send(w.change(plan, w.approve(plan)))).reason, "operation_denied");
  assert.equal(w.provider.calls.length, 1);
});

test("a context is made by the host and cannot be copied or used from inside the provider", async (t) => {
  const w = world(t);
  const real = w.context();
  for (const fake of [{ ...real }, structuredClone(real), JSON.parse(JSON.stringify(real))]) assert.equal((await w.send(w.read(), fake)).reason, "context_not_host_made");
  let inner = "";
  w.provider.reply = async () => {
    // Once only, or a gate without the check would never end.
    if (w.provider.calls.length === 1) inner = String((await w.send(w.read(), real)).reason);
    return ok({});
  };
  await w.send(w.read(), real);
  assert.equal(inner, "context_not_host_made");
  assert.equal(w.provider.calls.length, 1);
});

test("budgets hold and come back only for work that was not done", async (t) => {
  const w = world(t, [profileOf("demo-gefi", "dev", (p) => void (p.budget = { calls_per_day: 3, cost_microusd_per_day: 1500, cost_microusd_per_operation: 1000 }))]);
  const plan = w.plan();
  w.provider.reply = () => ({ ...ok(null), cost_microusd: 700 });
  assert.equal((await w.send(w.change(plan, w.approve(plan)))).status, "ok");
  assert.equal(w.ledger.usage("demo-gefi", "dev").cost, 700);
  w.provider.state.clear();
  const next = w.plan();
  assert.equal((await w.send(w.change(next, w.approve(next)))).reason, "budget_exhausted");
  w.provider.reply = () => ok({});
  assert.deepEqual([(await w.send(w.read())).status, (await w.send(w.read())).status, (await w.send(w.read())).reason], ["ok", "ok", "budget_exhausted"]);
  w.now = NOW + 86_400;
  assert.equal((await w.send(w.read())).status, "ok");
});

test("capabilities name what the caller may do, without provider IDs", async (t) => {
  const w = world(t);
  const mine = w.gate.capabilities(w.context(), "demo-gefi", "dev");
  assert.ok(mine.find((c) => c.alias === "worker-a")!.operations.includes("deploy"));
  assert.deepEqual(mine.find((c) => c.alias === "frozen-a")!.operations, ["inspect", "metrics", "health"]);
  assert.ok(!JSON.stringify(mine).includes(w.profile().resources[0]!.id));
  assert.throws(() => w.gate.capabilities(w.context("demo-two"), "demo-gefi", "dev"), { code: "profile_unknown" });
  assert.equal(w.provider.touched, 0);
});

test("an answer of the adapter that has no known form is no answer", async (t) => {
  const w = world(t);
  const fine = ok({ state: "active" });
  const broken: [string, object][] = [
    ["an outcome of its own", { ...fine, outcome: "approved" }], ["a negative cost", { ...fine, cost_microusd: -1 }], ["a cost that is no number", { ...fine, cost_microusd: NaN }],
    ["a cursor that is no text", { ...fine, next: { page: 2 } }], ["too large", ok("x".repeat(20_000_000))],
  ];
  for (const [name, reply] of broken) {
    w.provider.reply = () => reply as never;
    const r = await w.send(w.read());
    assert.notEqual(r.status, "ok", name);
    assert.deepEqual([r.reason, r.data], ["internal", null], name);
  }
  w.provider.reply = () => fine;
  assert.equal((await w.send(w.read())).status, "ok");
});
