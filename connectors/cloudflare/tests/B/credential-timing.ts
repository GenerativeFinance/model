/** Cold same-generation bursts against a synthetic verifier. Nothing leaves the process. */
import assert from "node:assert/strict";
import { setImmediate } from "node:timers/promises";
import { Credentials } from "../../identity/credentials.ts";
import { RULES } from "../../policy/operations.ts";
import { World } from "./world.ts";

const world = new World();
try {
  let verificationCalls = 0;
  const credentials = new Credentials(world.vault, {
    verify: async () => {
      verificationCalls++;
      await setImmediate();
      return { status: "active", expires_at: null };
    },
  }, world.ledger, world.clock);
  const profile = world.profile();
  const rule = RULES.get("inspect:worker")!;
  const times: number[] = [];
  const calls: number[] = [];
  for (let n = 0; n < 60; n++) {
    credentials.forget();
    const before = verificationCalls;
    const start = performance.now();
    const leases = await Promise.all(Array.from({ length: 32 }, () => credentials.lease(profile, rule, null)));
    const duration = performance.now() - start;
    assert.ok(leases.every((lease) => lease.generation === leases[0]!.generation));
    leases.forEach((lease) => lease.secret.destroy());
    if (n >= 10) {
      times.push(duration);
      calls.push(verificationCalls - before);
    }
  }
  times.sort((a, b) => a - b);
  console.log(JSON.stringify({ integration: "mock", node: process.version, bursts: times.length, leasesPerBurst: 32,
    verifierCalls: calls.reduce((a, b) => a + b, 0), minCallsPerBurst: Math.min(...calls), maxCallsPerBurst: Math.max(...calls),
    p50Ms: +times[24]!.toFixed(3), p95Ms: +times[47]!.toFixed(3) }, null, 2));
} finally {
  world.close();
}
