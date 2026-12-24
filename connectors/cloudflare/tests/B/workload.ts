/**
 * A fixed workload, run twice from a clean state: calls, time, bytes, and whether the normalized answers are the same.
 * `node tests/B/workload.ts`. integration: mock
 */
import { performance } from "node:perf_hooks";
import { digest } from "../../policy/canonical.ts";
import { ok, PROJECTS, World } from "./world.ts";

async function once() {
  const w = new World();
  w.provider.reply = (c) => ok(c.operation === "list" ? w.profile("demo-gefi").resources.map((r) => ({ id: r.id, state: "active" })) : { state: "active", bindings: [] });
  const answers: unknown[] = [];
  let bytes = 0;
  const times: number[] = [];
  const send = async (request: Record<string, unknown>, project = "demo-gefi"): Promise<void> => {
    const start = performance.now();
    const r = await w.send(request, w.context(project));
    times.push(performance.now() - start);
    bytes += Buffer.byteLength(JSON.stringify(request)) + Buffer.byteLength(JSON.stringify(r));
    answers.push([r.status, r.reason, r.redaction, Array.isArray(r.data) ? r.data.length : digest(r.data)]);
  };
  for (const project of PROJECTS)
    for (let i = 0; i < 10; i++) {
      await send(w.read({}, project), project); // allowed
      await send({ ...w.read({}, project), ref: w.ref("worker-a", project === "demo-gefi" ? "demo-two" : "demo-gefi") }, project); // foreign
      const plan = w.plan({}, "worker-a", project);
      await send(w.change(plan, null), project); // no approval
    }
  const plan = w.plan();
  await send(w.change(plan, w.approve(plan))); // approved
  const calls = { execute: w.provider.calls.length, observe: w.provider.observations.length, verify: w.verifications };
  for (const c of w.ledger.journal.chains()) w.ledger.journal.verify(c);
  w.close();
  times.sort((a, b) => a - b);
  return { requests: answers.length, calls, bytes, ms: { total: Math.round(times.reduce((a, b) => a + b, 0)), p50: +times[times.length >> 1]!.toFixed(2) }, answers: digest(answers as never) };
}

const [first, second] = [await once(), await once()];
console.log(JSON.stringify({ integration: "mock", first, second, same_answers: first.answers === second.answers, same_calls: digest(first.calls) === digest(second.calls) }, null, 2));
