/** What may change between the moments of one request. Each safeguard is tested where no other one would act. */
import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { digest } from "../../policy/canonical.ts";
import { Cursors } from "../../policy/cursor.ts";
import { RULES } from "../../policy/operations.ts";
import { stamp } from "../../policy/shape.ts";
import { type Draft, NOW, ok, profileOf, sign, World } from "./world.ts";

function world(t: TestContext): World {
  const w = new World([profileOf("demo-gefi"), profileOf("demo-two")]);
  t.after(() => w.close());
  return w;
}
const second = (p: Draft): void => void (p.version = 2);

test("what was withdrawn before a request stops it before any credential or state is read", async (t) => {
  const w = world(t);
  const plan = w.plan();
  const a = w.approve(plan);
  w.withdraw("approval", digest(a));
  assert.equal((await w.send(w.change(plan, a))).reason, "approval_revoked");
  const early = w.approval(plan);
  w.withdraw("approval", digest(early));
  assert.throws(() => w.ledger.recordApproval(sign("reviewer", early)), { code: "approval_revoked" }, "also when it was withdrawn before it arrived");
  w.withdraw("principal", "demo-gefi-agent");
  assert.equal((await w.send(w.read())).reason, "principal_revoked");
  assert.deepEqual([w.provider.touched, w.verifications, w.ledger.attempts().length], [0, 0, 0]);
});

test("a policy that moves while a change is prepared stops it", async (t) => {
  const cases: [string, (w: World) => void][] = [
    ["epoch_stale", (w) => {
      w.ledger.engageHalt();
      w.release();
      for (const p of w.profiles.values()) w.ledger.activateProfile(sign("issuer", p));
    }],
    ["profile_unknown", (w) => { w.ledger.engageHalt(); w.release(); }],
    ["profile_conflict", (w) => void w.ledger.activateProfile(sign("issuer", profileOf("demo-gefi", "dev", second)))],
    ["profile_revoked", (w) => w.withdraw("profile", digest(w.profile()))],
    ["principal_revoked", (w) => w.withdraw("principal", "demo-gefi-agent")],
    ["plan_expired", (w) => void (w.now += 60)],
    ["clock_moved_backwards", (w) => void (w.now -= 60)],
  ]; // prettier-ignore
  for (const [reason, act] of cases) {
    const w = world(t);
    const plan = w.plan({ expires_at: stamp(NOW + 60) });
    const request = w.change(plan, w.approve(plan));
    w.provider.onObserve = () => act(w);
    const r = await w.send(request);
    assert.equal(r.reason, reason);
    assert.equal(w.ledger.stateOf(r.attempt!), "cancelled", "also when the clock went back or work is halted");
    assert.equal(w.provider.calls.length, 0, reason);
  }
});

test("an approval given under one profile does not cover the next one, also when its plan was written for that one", async (t) => {
  const w = world(t);
  const next = profileOf("demo-gefi", "dev", second);
  const plan = w.plan({ profile_digest: digest(next) });
  const early = w.approve(plan, { profile_digest: digest(w.profile()) });
  w.ledger.activateProfile(sign("issuer", next));
  assert.equal((await w.send(w.change(plan, early))).reason, "approval_mismatch");
  assert.equal(w.provider.calls.length, 0);
});

test("a credential that is withdrawn or rotated between its checks is not used", async (t) => {
  const w = world(t);
  const { handle } = w.profile().vault[0]!;
  const verify = (act: () => void) => {
    const status = { status: "active" as const, expires_at: null };
    Object.defineProperty(w, "token", { configurable: true, get: () => (act(), status) });
  };
  verify(() => w.withdraw("credential", `${handle}#1`));
  assert.equal((await w.send(w.read())).reason, "credential_revoked");
  const open = w.vault.open.bind(w.vault);
  w.vault.open = (h, g) => (w.vault.rotate(h), open(h, g));
  assert.equal((await w.send(w.read({}, "demo-two"), w.context("demo-two"))).reason, "credential_changed");
  assert.equal(w.provider.touched, 0);
});

test("a withdrawn credential is refused before its secret is opened, and a leased generation cannot be swapped", async (t) => {
  const w = world(t);
  const { handle } = w.profile().vault[0]!;
  const rule = RULES.get("inspect:worker")!;
  w.vault.rotate(handle);
  await assert.rejects(w.credentials.lease(w.profile(), rule, null, 1), { code: "credential_changed" });
  w.withdraw("credential", `${handle}#2`);
  w.vault.open = () => assert.fail("opened");
  assert.equal((await w.send(w.read())).reason, "credential_revoked");
  assert.equal(w.verifications, 0);
});

test("a cursor has one spelling", () => {
  const cursors = new Cursors(Buffer.alloc(32, 7));
  const binding = { project: "demo-gefi", environment: "dev", principal: "a", session: "s", profile_digest: "0".repeat(64), epoch: 1, generation: 1, operation: "list", kind: "worker", ref: "r" } as const;
  const letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
  let twins = 0;
  for (const next of ["1", "12", "123"]) {
    const cursor = cursors.seal(binding, next, NOW);
    assert.equal(cursors.open(binding, cursor, NOW), next);
    for (const letter of letters) {
      const twin = cursor.slice(0, -1) + letter;
      if (twin === cursor) continue;
      if (Buffer.from(twin, "base64url").equals(Buffer.from(cursor, "base64url"))) twins++;
      assert.throws(() => cursors.open(binding, twin, NOW), { code: "cursor_invalid" });
    }
  }
  assert.ok(twins > 0, "some other spellings decode to the same bytes");
});

test("a verified token is not asked about again for a minute, except after it was withdrawn", async (t) => {
  const w = world(t);
  for (let i = 0; i < 5; i++) await w.send(w.read());
  assert.equal(w.verifications, 1);
  w.now += 61;
  await w.send(w.read());
  assert.equal(w.verifications, 2);
  w.credentials.forget();
  await w.send(w.read());
  assert.equal(w.verifications, 3);
});

test("ambient credentials are never used", async (t) => {
  const w = world(t);
  const names = ["CLOUDFLARE_API_TOKEN", "CF_API_TOKEN", "CLOUDFLARE_API_KEY", "CLOUDFLARE_EMAIL", "CLOUDFLARE_ACCOUNT_ID"];
  const before = names.map((n) => process.env[n]);
  t.after(() => names.forEach((n, i) => (before[i] === undefined ? delete process.env[n] : (process.env[n] = before[i]))));
  for (const n of names) process.env[n] = "ambient-value";
  w.vault.withdraw(w.profile().vault[0]!.handle);
  assert.equal((await w.send(w.read())).reason, "credential_unavailable");
  const seen: string[] = [];
  w.provider.reply = (_c, _s, raw) => (seen.push(raw), ok({}));
  await w.send(w.read({}, "demo-two"), w.context("demo-two"));
  assert.ok(seen.length === 1 && !seen.includes("ambient-value"));
});

test("a deadline ends a slow change as unknown, and a slow read as failed", async (t) => {
  const w = world(t);
  w.provider.reply = (_c, control) => new Promise((resolve) => control.signal.addEventListener("abort", () => resolve(ok({}))));
  assert.equal((await w.send(w.read({ deadline_ms: 30 }))).status, "failed");
  const plan = w.plan();
  assert.equal((await w.send(w.change(plan, w.approve(plan), { deadline_ms: 60 }))).status, "unknown_effect");
  assert.equal(w.ledger.unresolved().length, 1);
});

test("a clear refusal by the provider ends a change without an unknown effect", async (t) => {
  const w = world(t);
  w.provider.reply = () => ({ outcome: "refused", status: 403, body: { errors: ["private text"] }, next: null, cost_microusd: 0 });
  const plan = w.plan();
  const r = await w.send(w.change(plan, w.approve(plan)));
  assert.deepEqual([r.status, r.data], ["failed", null]);
  assert.equal(w.ledger.unresolved().length, 0);
  assert.equal(w.events().at(-1)!.provider_status, 403);
  assert.ok(!JSON.stringify([r, w.events()]).includes("private text"));
});
