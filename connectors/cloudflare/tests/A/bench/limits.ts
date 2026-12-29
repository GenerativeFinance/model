/** Repeatable offline workload for coalescing, rate admission and durable reservations. */
import { mkdtempSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { digest } from "../../../contracts/v1/canonical.ts";
import { REGISTRY_DIGEST } from "../../../registry/registry.ts";
import type { CanaryKey } from "../../../transport/canary.ts";
import { SqliteCanaryLedger } from "../../../transport/canary-store.ts";
import { RateAccountant } from "../../../transport/ratelimit.ts";
import { ManualClock } from "../../../testing.ts";
import { makeGateway, WORKER_VERSION } from "../gateway-fixture.ts";

const round = (n: number) => Math.round(n * 1000) / 1000;
function timings(samples: number[]) {
  const sorted = samples.toSorted((a, b) => a - b);
  return { samples: sorted.length, medianMs: round(sorted[Math.floor(sorted.length / 2)]!), p95Ms: round(sorted[Math.ceil(sorted.length * 0.95) - 1]!) };
}

async function readBurst() {
  const { gateway, target, transport } = makeGateway(64);
  const input = { target, path: { version_id: "version-1" } };
  const start = performance.now();
  await Promise.all(Array.from({ length: 64 }, () => gateway.read(WORKER_VERSION, input)));
  return { ms: performance.now() - start, sends: transport.requests.length };
}
const bursts = [];
for (let i = 0; i < 80; i += 1) {
  const sample = await readBurst();
  if (i >= 20) bursts.push(sample);
}

const clock = new ManualClock();
const bucket = new RateAccountant();
const admissions = [];
for (let i = 0; i < 120; i += 1) {
  clock.advance(300_000);
  const start = performance.now();
  for (let j = 0; j < 1200; j += 1) if (bucket.admit("synthetic", "rest", clock)) throw new Error("admitted too few");
  if (!bucket.admit("synthetic", "rest", clock)) throw new Error("admitted too many");
  if (i >= 20) admissions.push(performance.now() - start);
}

const raw = {
  contract: "gefi.cloudflare.canary.v1", enabled: true, environment: "dev", account_id: "0".repeat(32), zone_ids: [],
  authorization: { ref: "approval-bench", approved_by: "owner", starts_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-01T01:00:00Z" },
  operations: ["workers.settings.get"], limits: { requests: 500, retries_per_call: 0, timeout_ms: 1000, response_bytes: 4096 },
};
const key: CanaryKey = { ref: raw.authorization.ref, config: digest(raw), registry: REGISTRY_DIGEST, integration: "mock" };
const folder = mkdtempSync(join(tmpdir(), "canary-bench-"));
const path = join(folder, "canary.sqlite");
const reserveTimes = [];
let ledger: SqliteCanaryLedger | undefined;
try {
  ledger = new SqliteCanaryLedger(path);
  ledger.open(raw, "mock", () => true);
  const start = performance.now();
  for (let i = 0; i < 500; i += 1) {
    const before = performance.now();
    const reservation = ledger.reserve(key, 500, "workers.settings.get", "2026-01-01T00:00:01Z");
    reserveTimes.push(performance.now() - before);
    ledger.settle(key, reservation, { outcome: "answered", status: 200, bytes: 1, duration_ms: 1,
      response_digest: null, rate_remaining: null });
  }
  const settledMs = round(performance.now() - start);
  const { requests } = ledger.usage(key);
  if (requests.length !== 500 || requests.some((each) => each.outcome !== "answered")) throw new Error("unexpected ledger count");
  console.log(JSON.stringify({ integration: "mock", node: process.version,
    readBurst64: { ...timings(bursts.map((sample) => sample.ms)), sendsPerBurst: bursts[0]!.sends },
    admit1200: timings(admissions), reserve500: { ...timings(reserveTimes), settledMs, count: requests.length, fileBytes: statSync(path).size },
  }, null, 2));
} finally {
  ledger?.close();
  rmSync(folder, { recursive: true, force: true });
}
