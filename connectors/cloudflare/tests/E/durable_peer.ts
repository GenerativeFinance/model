/**
 * Another process with the engine or the budget on a shared file, used by `durable.test.ts`. It prints one word for each
 * request. The effect is a line in a file, so that all effects of all processes can be counted.
 */
import { appendFileSync, existsSync } from "node:fs";
import { DAY, SignalError } from "../../metrics/basics.ts";
import { Autonomy, scopeDigest, type OperatorDecision } from "../../automation/autonomy.ts";
import { Engine } from "../../automation/engine.ts";
import { MonitorStore } from "../../automation/store.ts";
import { RUNBOOK_DIGEST, runbook } from "../../automation/runbooks.ts";
import { BudgetGuard } from "../../cost/budget.ts";
import { money } from "../../cost/money.ts";
import { NOW, OWNER, scope } from "./world.ts";

const [job = "", path = "", effects = "", gate = "", worker = "", ...ids] = process.argv.slice(2);
while (!existsSync(gate)) await new Promise((done) => { setTimeout(done, 1); });

const store = new MonitorStore(path, OWNER), said: string[] = [];
const guard = new BudgetGuard({ project: OWNER.project, limit: money("1", "USD"), maxCalls: 20, approval: "a", expiresAt: NOW + 30 * DAY }, store);
if (job === "budget") {
  for (const id of ids) said.push(guard.reserve(`${worker}-${id}`, money("0.01", "USD"), 1, NOW).granted ? "granted" : "refused");
} else {
  const port = { consume: () => Promise.resolve(true), stands: () => Promise.resolve(true) };
  const autonomy = new Autonomy(RUNBOOK_DIGEST, scopeDigest(scope()), port, store);
  // Marked as live only to reach the enabled state in a test. No such evidence exists.
  const pretend = { simulated: false, windows: ["a", "b"].map((id) => ({ id, cases: 50, verifiedBps: 9_500, outOfScope: 0, falseActions: 0 })), haltRecoveryBps: 10_000, independentReview: "person-b" };
  for (const to of ["propose", "shadow", "enabled"] as const) {
    const decision: OperatorDecision = { reference: `${worker}-${to}`, operator: "operator-a", to, runbooks: RUNBOOK_DIGEST, scope: scopeDigest(scope()), issuedAt: NOW, expiresAt: NOW + DAY };
    await autonomy.change(decision, NOW, pretend);
  }
  const engine = new Engine({
    scope: () => scope(), principal: "agent-e", worker, autonomy, leases: store, budget: guard, callCost: money("0.01", "USD"), receipts: store,
    clock: { now: () => NOW, sleep: () => Promise.resolve() }, controller: () => "ready", verifier: { principal: "reader-b", confirm: () => Promise.resolve(true) },
    effects: {
      preconditions: (id) => Promise.resolve(new Set(runbook(id).preconditions)),
      run: (_, target) => {
        appendFileSync(effects, `${worker} ${target}\n`);
        if (job === "crash") process.kill(process.pid, "SIGKILL");
        return Promise.resolve("succeeded");
      },
    },
  });
  for (const id of ids) {
    const [name = "", target = "worker-a"] = id.split("@");
    try {
      const receipt = await engine.handle({ id: name, runbook: "retry_inventory_read", revision: 1, target, scope: scopeDigest(scope()), expiresAt: NOW + DAY, requestedBy: "monitor" });
      said.push(`${receipt.result}:${receipt.reason}`);
    } catch (error) { said.push(error instanceof SignalError ? error.reason : String(error)); }
  }
}
store.close();
process.stdout.write(JSON.stringify(said));
