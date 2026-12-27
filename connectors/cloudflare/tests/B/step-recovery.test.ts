import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { test, type TestContext } from "node:test";
import { backUp, restore } from "../../audit/recovery.ts";
import { Register } from "../../audit/register.ts";
import { disagreements } from "../../audit/review.ts";
import { digest } from "../../policy/canonical.ts";
import { Ledger } from "../../policy/ledger.ts";
import { DEPLOYMENT } from "../../policy/state.ts";
import { type Member, Releases, reason, releaseProfile, why } from "./release.ts";
import { sign } from "./world.ts";

const PROCESSES = 6;
const started = (t: TestContext, ...args: ConstructorParameters<typeof Releases>): Releases => {
  const x = new Releases(...args);
  t.after(x.close);
  return x;
};
/** Several processes, each with its own connection to the same file, that begin at the same moment. */
async function race(x: Releases, turns: (process: number) => Member[], processes = PROCESSES, die = false): Promise<string[]> {
  const { w } = x;
  const start = Date.now() + 1500;
  const caller = { principal: { kind: "agent", id: "demo-gefi-agent" }, task: "task-one", session: "session-one" };
  const jobs = Array.from({ length: processes }, (_, i) => {
    const file = join(w.dir, `steps-${i}-${start}.json`);
    const own = turns(i).map((m) => ({ plan: m.plan, digest: digest(m.plan), target: w.references.resolve(w.profile(), m.plan.ref), request: w.change(m.plan as never, m.approval) }));
    writeFileSync(file, JSON.stringify({ path: w.ledger.path, now: w.now, caller, handle: w.profile().vault[1]!.handle, turns: own, start, die }));
    // A process that was killed still wrote what it had sent.
    return new Promise<string[]>((done, fail) => execFile(process.execPath, ["--disable-warning=ExperimentalWarning", join(import.meta.dirname, "step-worker.ts"), file], (error, stdout, stderr) => (stdout ? done(JSON.parse(stdout) as string[]) : fail(error ?? new Error(stderr)))));
  });
  return (await Promise.all(jobs)).flat();
}
const sent = (outcomes: readonly string[]): string[] => outcomes.filter((o) => o.startsWith("sent"));

test("many processes do each step of a release once, and in order", async (t) => {
  const x = started(t);
  const m = x.single([10, 50, 100]);
  const outcomes = await race(x, () => Array.from({ length: 12 }, () => m));
  const steps = sent(outcomes);
  assert.ok(steps.length >= 1, "at least one process got through");
  assert.equal(new Set(steps).size, steps.length, "no step was sent twice");
  assert.deepEqual([...new Set(outcomes)].filter((o) => !o.startsWith("sent") && !["resource_busy", "approval_consumed", "environment_busy"].includes(o)), []);
  const events = x.w.events().filter((e) => e.event === "step_sent" && e.outcome === "allowed");
  assert.equal(events.length, steps.length, "every step that was sent is in the audit chain");
  assert.equal(x.states(m).filter((s) => s === "done").length, steps.length);
  assert.equal(x.w.events().filter((e) => e.approval_id === m.approval.approval_id && e.event === "admitted" && e.outcome === "allowed").length >= steps.length, true);
});

test("many processes with different releases: one environment, one release", async (t) => {
  const x = started(t);
  const rivals = ["worker-a", "worker-b", "worker-c"].map((alias) => x.single([50, 100], alias));
  const outcomes = await race(x, (i) => Array.from({ length: 1 }, () => rivals[i % 3]!));
  const plans = new Set(sent(outcomes).map((o) => o.split(" ")[1]));
  assert.equal(plans.size, 1, "only one release got the environment");
  assert.equal(new Set(sent(outcomes)).size, sent(outcomes).length);
  const open = rivals.filter((m) => x.states(m).length > 0);
  assert.equal(open.length, 1, "nothing was reserved for the others");
});

test("a killed process leaves its step unknown, and nobody sends it again", async (t) => {
  const x = started(t);
  const m = x.single([50, 100]);
  assert.equal(sent(await race(x, () => [m], 1, true)).length, 1);
  assert.equal(x.states(m)[0], "sent");
  assert.deepEqual(disagreements(x.w.ledger), [], "a step on its way is no contradiction");
  const requests = x.cloud.requests.length;
  const attempt = async (code: string): Promise<void> => {
    assert.notEqual(why(await x.step(m)), "ok");
    assert.equal(reason(x.w), code);
  };
  await attempt("resource_busy"); // It may still be running.
  x.w.now += 3600 + 60;
  x.build(new Ledger(x.w.ledger.path, x.w.keyring, x.w.clock));
  x.w.ledger.recover();
  assert.equal(x.states(m)[0], "unknown");
  assert.notEqual(why(await x.step(m)), "ok");
  assert.equal(x.cloud.effects.length, 0);
  assert.equal(x.cloud.requests.length, requests, "nothing reached the provider");
});

test("a restore gives no release its authority back, and a step after the backup is not sent again", async (t) => {
  const x = started(t);
  const { w } = x;
  const m = x.single([10, 50, 100]);
  assert.equal(why(await x.step(m)), "ok"); // The upload and the first share.
  const waiting = x.release([x.draft("worker-b", "demo-two", "deploy", [100])])[0]!;
  const unused: Member = { plan: waiting, approval: x.approve(waiting) };
  const register = new Register(join(w.dir, "register.jsonl"), null, w.clock);
  register.note("epoch", String(w.ledger.status().epoch));
  const noted = backUp(w.ledger, join(w.dir, "backup"), register.entries(), w.now);
  assert.equal(why(await x.step(m)), "ok"); // The backup does not know of this step.
  const [effects, serving] = [x.cloud.effects.length, x.serving()];
  w.ledger.close();

  const target = join(w.dir, "restored.sqlite");
  restore(join(w.dir, "backup"), noted, target, register.entries(), w.keyring, w.clock);
  x.build(new Ledger(target, w.keyring, w.clock));
  assert.deepEqual(x.states(m), ["done", "done", "pending", "pending"], "the restored file is older");
  w.release();
  for (const p of w.profiles.values()) w.ledger.activateProfile(sign("issuer", p));
  for (const member of [m, unused]) for (let i = 0; i < 3; i++) assert.notEqual(why(await x.step(member)), "ok");
  assert.throws(() => w.ledger.recordApproval(sign("reviewer", m.approval)), { code: "epoch_stale" });
  assert.equal(x.cloud.effects.length, effects);
  assert.deepEqual(x.serving(), serving);
  assert.equal(w.ledger.releaseStatus(digest(m.plan)).state === "done", false);

  // The way on: a person approves a release that repairs what the old one left, from the state that is there now.
  const [repair] = x.release([x.draft("worker-a", "demo-gefi", "deploy", [100])], { recovers: m.plan.release.digest });
  assert.equal(why(await x.step({ plan: repair!, approval: x.approve(repair!) })), "ok");
  assert.equal(x.serving()[0]!.percent, 100);
});

test("staging and production have their own releases, approvals and locks", async (t) => {
  for (const environment of ["staging", "prod"] as const) {
    const x = started(t, [releaseProfile("demo-gefi", environment), releaseProfile("demo-two", environment)], environment);
    const m = x.single([50, 100]);
    assert.equal(why(await x.step(m)), "ok", environment);
    assert.equal(why(await x.step(m)), "ok", environment);
    assert.equal(x.cloud.effects.filter((e) => e.operation === DEPLOYMENT).length, 2);
    for (const other of ["dev", environment === "prod" ? "staging" : "prod"] as const) {
      const plan = x.stored({ ...x.release([x.draft("worker-a", "demo-gefi", "deploy", [100])])[0]!, environment: other });
      const before = x.cloud.requests.length;
      assert.notEqual(why(await x.step({ plan, approval: { approval_id: m.approval.approval_id } })), "ok");
      assert.throws(() => x.approve(plan), { name: /./ });
      assert.equal(x.cloud.requests.length, before);
    }
  }
});

test("two projects do not wait for each other in one ledger", async (t) => {
  const x = started(t, [releaseProfile("demo-gefi", "dev"), releaseProfile("demo-two", "dev")]);
  const [one, two] = [x.single([50, 100], "worker-a", "demo-gefi"), x.single([50, 100], "worker-a", "demo-two")];
  assert.deepEqual((await Promise.all([x.step(one), x.step(two)])).map(why), ["ok", "ok"], "projects are independent");
});
