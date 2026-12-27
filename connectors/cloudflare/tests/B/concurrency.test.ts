import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { promisify } from "node:util";
import { disagreements, gaps } from "../../audit/review.ts";
import { ok, profileOf, World } from "./world.ts";

const run = promisify(execFile);
const PROCESSES = 6;

async function race(w: World, plan: ReturnType<World["plan"]>, requests: (process: number) => unknown[]): Promise<string[]> {
  const profile = w.profile();
  const start = Date.now() + 1500;
  const jobs = Array.from({ length: PROCESSES }, async (_, i) => {
    const file = join(w.dir, `job-${i}-${start}.json`);
    const caller = { principal: { kind: "agent", id: "demo-gefi-agent" }, task: "task-one", session: "s" };
    writeFileSync(file, JSON.stringify({ path: w.ledger.path, now: w.now, caller, plan, target: w.references.resolve(profile, plan.ref), handle: profile.vault[1]!.handle, requests: requests(i), start }));
    const { stdout } = await run(process.execPath, ["--disable-warning=ExperimentalWarning", join(import.meta.dirname, "worker.ts"), file]);
    return JSON.parse(stdout) as string[];
  });
  return (await Promise.all(jobs)).flat();
}

test("many processes use one approval once", async (t) => {
  const w = new World([profileOf("demo-gefi")]);
  t.after(() => w.close());
  const plan = w.plan();
  const approvals = Array.from({ length: 20 }, () => w.approve(plan));
  const outcomes = await race(w, plan, () => approvals.map((a) => w.change(plan, a)));
  assert.equal(outcomes.length, PROCESSES * 20);
  const sent = outcomes.filter((o) => o === "sent").length;
  assert.ok(sent >= 1 && sent <= 20, `${sent} sent`);
  assert.deepEqual([...new Set(outcomes)].filter((o) => !["sent", "approval_consumed", "resource_busy"].includes(o)), []);
  const used = w.events().filter((e) => e.event === "dispatched" && e.outcome === "allowed").map((e) => e.approval_id);
  assert.equal(used.length, sent);
  assert.equal(new Set(used).size, sent, "no approval was used twice");
  assert.deepEqual([...gaps(w.ledger), ...disagreements(w.ledger)], []);
  w.ledger.journal.verify("demo-gefi");
});

test("many processes with one idempotency key run one change", async (t) => {
  const w = new World([profileOf("demo-gefi")]);
  t.after(() => w.close());
  const plan = w.plan();
  const request = w.change(plan, w.approve(plan));
  const outcomes = await race(w, plan, () => [request, request]);
  assert.deepEqual(outcomes.toSorted().reverse(), ["sent", ...Array<string>(PROCESSES * 2 - 1).fill("repeated")]);
});

test("a budget is not overdrawn by parallel requests in one process", async (t) => {
  const w = new World([profileOf("demo-gefi", "dev", (p) => void (p.budget.calls_per_day = 10))]);
  t.after(() => w.close());
  w.provider.reply = () => new Promise((resolve) => setTimeout(() => resolve(ok({})), 5));
  const results = await Promise.all(Array.from({ length: 40 }, () => w.send(w.read())));
  assert.equal(results.filter((r) => r.status === "ok").length, 10);
  assert.equal(w.provider.calls.length, 10);
});
