import { demoContext, demoPorts, ManualClock, MockTransport, ok, respond } from "../../testing.ts";
import { Deadline } from "../../transport/clock.ts";
import { CursorSealer } from "../../transport/cursor.ts";
import { Gateway } from "../../transport/gateway.ts";
import { RateAccountant } from "../../transport/ratelimit.ts";

export const WORKER_VERSION = "workers.versions.get";

export function makeGateway(maxCostUnits: number, retry = false) {
  const clock = new ManualClock(1_000);
  const deadline = new Deadline(clock, 5_000);
  const context = demoContext();
  const target = context.resources.find((each) => each.kind === "worker")!;
  const transport = new MockTransport((_, index) => retry && index === 0 ? respond(503, "") : ok({ id: "version-1" }));
  const gateway = new Gateway({
    context, clock, deadline, ports: demoPorts(transport), rates: new RateAccountant(),
    authorization: { decision: "allow", policyRevision: context.policyRevision, authorizationRef: "mock",
      operations: [WORKER_VERSION], maxCostUnits, expiresAtMs: context.lease.expiresAtMs, approval: null },
    operations: [WORKER_VERSION], enabledOperations: new Set([WORKER_VERSION]), quarantined: new Set(),
    sealer: new CursorSealer(Buffer.alloc(32)), cursorBinding: "synthetic",
  });
  return { gateway, target, transport };
}
