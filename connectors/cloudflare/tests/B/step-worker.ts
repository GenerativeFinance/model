/** One process of the race for the steps of one release. It has no provider: "sent" is the moment before the request. */
import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import type { Target } from "../../identity/profile.ts";
import type { ChangeRequest, Plan, StepPlan } from "../../policy/documents.ts";
import { Keyring } from "../../policy/keyring.ts";
import { type Caller, Ledger } from "../../policy/ledger.ts";
import { codeOf } from "../../policy/reasons.ts";

interface Turn { readonly plan: StepPlan; readonly digest: string; readonly target: Target; readonly request: ChangeRequest }
const job = JSON.parse(readFileSync(process.argv[2]!, "utf8")) as { path: string; now: number; caller: Caller; handle: string; turns: Turn[]; start: number; die: boolean };
const ring = new Keyring({ none: { actor: "none", kind: "human", role: "operator", alg: "hmac-sha256", secret: randomBytes(32) } });
const ledger = new Ledger(job.path, ring, () => job.now);
while (Date.now() < job.start) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 1);
const out: string[] = [];
for (const { plan, digest, target, request } of job.turns) {
  let attempt: string | null = null;
  try {
    const a = ledger.admit(job.caller, request, () => target, plan as unknown as Plan);
    if (a.earlier) {
      out.push("repeated");
      continue;
    }
    attempt = a.attempt;
    const next = ledger.stepsOf(digest).find((s) => s.state !== "done")!;
    const step = ledger.sendStep(attempt, 1, job.handle, { operation: next.grant.operation, observed: next.grant.before_digest, bodies: [next.grant.body_digest!], result: null, newest: null, beside: null });
    out.push(`sent ${digest} ${step.step}`);
    if (job.die) break; // The process ends between the request and its answer.
    ledger.closeStep(digest, step.step, "done", null);
    ledger.finish(attempt, "succeeded");
  } catch (error) {
    out.push(codeOf(error));
    if (attempt) try { ledger.finish(attempt, "cancelled", { reason: "internal" }); } catch { /* It is closed already. */ }
  }
}
process.stdout.write(JSON.stringify(out));
if (job.die) process.kill(process.pid, "SIGKILL");
ledger.close();
