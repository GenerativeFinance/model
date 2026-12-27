/**
 * Random work on one ledger, and what has to stay true after every step of it. integration: mock
 *
 * The other suites try what somebody thought of. This one mixes approvals, attempts, lost answers, restarts, withdrawals,
 * halts and time in an order that nobody chose. Each sequence has a number, and a failure names it, so it can be run
 * again. The rules are written against the audit chain and the provider, not against the tables of the ledger.
 */
import assert from "node:assert/strict";
import { join } from "node:path";
import { test } from "node:test";
import { disagreements, exportChain, gaps, verifyExport } from "../../audit/review.ts";
import { digest } from "../../policy/canonical.ts";
import type { Approval, SimplePlan } from "../../policy/documents.ts";
import { Ledger } from "../../policy/ledger.ts";
import { ok, profileOf, sign, World } from "./world.ts";

const FINAL = ["succeeded", "failed", "cancelled", "withheld"];
const SEQUENCES = 40;
const STEPS = 45;

/** Mulberry32: small, and the same everywhere. Not for security. */
function numbers(seed: number): (below: number) => number {
  let a = seed;
  return (below) => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return Math.floor((((t ^ (t >>> 14)) >>> 0) / 4_294_967_296) * below);
  };
}

async function sequence(seed: number, seen: Map<string, number>): Promise<void> {
  const pick = numbers(seed);
  const budget = seed % 4 === 0 ? 3 : 40;
  const w = new World([profileOf("demo-gefi", "dev", (p) => void (p.budget.calls_per_day = budget)), profileOf("demo-two")]);
  try {
    const given: { plan: SimplePlan; approval: Approval; request: Record<string, unknown> }[] = [];
    const own = new Set(w.profile().resources.map((r) => r.id));
    const withdrawn = new Set<string>();
    const ended = new Map<string, string>();
    let halted = false;
    let events = 0;
    const count = (what: string): void => void seen.set(what, (seen.get(what) ?? 0) + 1);
    const answers = ["ok", "refused", "lost", "lost after it was done"] as const;
    w.provider.reply = (call) => {
      assert.ok(!halted, `${seed}: something was sent during a halt`);
      const answer = answers[pick(answers.length)]!;
      if (call.desired_state_digest === null || answer === "ok") return ok({ state: "active" });
      if (answer === "refused") return { ...ok(null), outcome: "refused", status: 409 };
      if (answer === "lost after it was done") w.provider.state.set(call.id!, call.desired_state_digest);
      return Promise.reject(new Error("no answer"));
    };
    const steps: [string, () => unknown][] = [
      ["approve", () => {
        const state = w.provider.state.get(w.profile().resources[0]!.id);
        const plan = w.plan({ ...(state ? { base_state_digest: state } : {}), desired_state_digest: digest(["state", seed, given.length]) });
        const approval = w.approve(plan);
        given.push({ plan, approval, request: w.change(plan, approval) });
      }],
      ["change", async () => { const g = pick(3) ? given.at(-1) : given[pick(given.length)]; if (g) count(`change ${(await w.send(pick(3) ? g.request : w.change(g.plan, g.approval))).status}`); }],
      ["two at once", async () => { const g = given.at(-1); if (g) await Promise.all([w.send(w.change(g.plan, g.approval)), w.send(w.change(g.plan, g.approval)), w.send(g.request)]); }],
      ["read", async () => { const r = await w.send(w.read()); count(`read ${r.reason === "budget_exhausted" ? r.reason : r.status}`); }],
      ["ask for a foreign resource", async () => assert.equal((await w.send(w.read({ ref: w.ref("worker-a", "demo-two") }))).status, "denied")],
      ["time passes", () => void (w.now += pick(2) ? 1 + pick(20) : 60 + pick(200))],
      ["restart", () => { w.ledger.close(); w.adopt(new Ledger(join(w.dir, "authority.sqlite"), w.keyring, w.clock)); w.ledger.recover(); }],
      ["look up what is unknown", async () => { for (const { attempt } of w.ledger.unresolved()) await w.gate.reconcile(attempt).then((x) => count(`looked up ${x}`), () => undefined); }],
      ["a person settles it", () => { if (pick(3) === 0) for (const { attempt } of w.ledger.unresolved()) w.ledger.resolve(sign("operator", { contract: "gefi.cloudflare.resolution.v1", attempt, finding: "not_applied" })); }],
      ["withdraw an approval", () => { const g = given[pick(given.length)]; if (g && pick(3) === 0) { w.withdraw("approval", digest(g.approval)); withdrawn.add(g.approval.approval_id); } }],
      ["halt", () => { if (pick(6) === 0) { w.ledger.engageHalt(); halted = true; } }],
      ["release", () => { if (halted) { w.release(); halted = false; w.activate(w.profile()); } }],
    ];
    // Approvals and changes are drawn more often, or most sequences would never come to an effect.
    const drawn = [...steps, ...steps.slice(0, 2), ...steps.slice(0, 2)];
    for (let i = 0; i < STEPS; i++) {
      const [name, step] = drawn[pick(drawn.length)]!;
      const [sent, before] = [w.provider.calls.length, new Set(withdrawn)];
      try {
        await step();
      } catch (error) {
        if ((error as Error).name !== "Denied") throw error;
      }
      count(name);
      const at = `sequence ${seed}, step ${i}, ${name}`;
      const chain = w.events();
      const fresh = chain.slice(events);
      events = chain.length;
      // 1. An approval is used by one attempt that was sent, and never after it was withdrawn.
      const used = chain.filter((e) => e.event === "dispatched" && e.outcome === "allowed" && e.approval_id !== null).map((e) => e.approval_id!);
      assert.equal(new Set(used).size, used.length, `${at}: an approval was used twice`);
      for (const e of fresh) if (e.event === "dispatched" && e.outcome === "allowed") assert.ok(!before.has(e.approval_id!), `${at}: a withdrawn approval was used`);
      // 2. Nothing is sent that is not on record before, and every record belongs to one request.
      assert.equal(w.provider.calls.length - sent, fresh.filter((e) => e.event === "dispatched" && e.outcome === "allowed").length, `${at}: sent and recorded differ`);
      // 3. A resource has at most one change without an end.
      assert.ok(w.ledger.unresolved("demo-gefi").length <= 1, `${at}: two open changes of one resource`);
      // 4. What has ended stays as it is.
      for (const { attempt, state } of w.ledger.attempts()) {
        if (ended.has(attempt)) assert.equal(state, ended.get(attempt), `${at}: an ended attempt changed`);
        else if (FINAL.includes(state)) ended.set(attempt, state);
      }
      // 5. The budget holds, also over restarts. All of a sequence is on one day.
      assert.ok(w.provider.calls.length <= budget, `${at}: more calls than the budget has`);
      // 6. The tables say what the chain says.
      assert.deepEqual(disagreements(w.ledger), [], at);
      // 7. Nobody else's project was touched.
      assert.ok(w.provider.calls.slice(sent).every((c) => own.has(c.id!)), `${at}: another project's call`);
    }
    // 8. The chain is whole, and the ledger agrees with it.
    w.ledger.recover(true);
    assert.deepEqual(gaps(w.ledger), [], `sequence ${seed}`);
    const { lines, head } = exportChain(w.ledger.journal, "demo-gefi");
    if (head) assert.equal(verifyExport(lines, head).length, w.events().length);
  } finally {
    w.close();
  }
}

test("whatever happens in whatever order, the rules hold", async (t) => {
  const seen = new Map<string, number>();
  const only = Number(process.env["SEQUENCE"] ?? 0);
  for (let seed = 1; seed <= SEQUENCES; seed++) if (!only || only === seed) await sequence(seed, seen);
  t.diagnostic(JSON.stringify(Object.fromEntries([...seen].sort())));
  if (only) return;
  // The sequences have to reach the interesting states, or they show nothing.
  for (const what of ["change ok", "change denied", "change failed", "change unknown_effect", "read ok", "looked up applied", "looked up not_applied", "read budget_exhausted", "restart", "halt"]) assert.ok((seen.get(what) ?? 0) > 0, `never happened: ${what}`);
});
