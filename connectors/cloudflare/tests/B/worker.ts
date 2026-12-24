/** One process of the concurrency test. It has its own provider, so the parent adds up the calls of all processes. */
import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import type { ChangeRequest, Plan } from "../../policy/documents.ts";
import { Keyring } from "../../policy/keyring.ts";
import { type Caller, Ledger } from "../../policy/ledger.ts";
import type { Target } from "../../identity/profile.ts";
import { codeOf } from "../../policy/reasons.ts";

const job = JSON.parse(readFileSync(process.argv[2]!, "utf8")) as { path: string; now: number; caller: Caller; plan: Plan; target: Target; handle: string; requests: ChangeRequest[]; start: number };
const ring = new Keyring({ none: { actor: "none", kind: "human", role: "operator", alg: "hmac-sha256", secret: randomBytes(32) } });
const ledger = new Ledger(job.path, ring, () => job.now);
while (Date.now() < job.start) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 1);
const out: string[] = [];
for (const request of job.requests) {
  try {
    const a = ledger.admit(job.caller, request, () => job.target, job.plan);
    if (a.earlier) {
      out.push("repeated");
      continue;
    }
    ledger.dispatch(a.attempt, 1, job.handle, job.plan.base_state_digest);
    out.push("sent");
    ledger.finish(a.attempt, "succeeded");
  } catch (error) {
    out.push(codeOf(error));
  }
}
ledger.close();
process.stdout.write(JSON.stringify(out));
