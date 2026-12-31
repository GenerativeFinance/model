/** Offline before/after profile. Use Node 22.24 or the repository's supported Node version. */
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { canonical, createConnector, OPERATIONS, resultToGefi, TOOLS } from "../../../index.ts";
import type { ProviderRequest, Result } from "../../../index.ts";
import { common, demoContext, demoPorts, FIXED_TIME, ManualClock, MockTransport, RESOURCES, respond, WORKER_SETTINGS } from "../../../testing.ts";
import { assertSafe } from "../../../transport/guard.ts";
import { SqliteCanaryLedger } from "../../../transport/canary-store.ts";
import { RateAccountant } from "../../../transport/ratelimit.ts";
import { RemoteReads } from "../../../transport/remote.ts";

const operation = "workers.settings.get";
const inspect = { tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "summary" } };
const account = "0".repeat(32);
const facts = { requestId: "req-1", requestDigest: "1".repeat(64), startedAt: FIXED_TIME, finishedAt: FIXED_TIME, wallMs: 1 };

function summary(samples: number[]) {
  const values = samples.toSorted((a, b) => a - b);
  const at = (p: number) => Number(values[Math.ceil(values.length * p) - 1]!.toFixed(3));
  return { medianMicros: at(0.5), p95Micros: at(0.95), count: samples.length };
}

function sample(count: number, work: () => unknown, repeat = 1) {
  for (let i = 0; i < 1000; i += 1) work();
  return summary(Array.from({ length: count }, () => {
    const start = performance.now();
    for (let i = 0; i < repeat; i += 1) work();
    return (performance.now() - start) * 1000 / repeat;
  }));
}

const context = demoContext();
function session(retry: boolean) {
  const fixed = new ManualClock();
  const clock = {
    now: () => fixed.now(),
    after: (ms: number, run: () => void) => ms < 500 ? (fixed.advance(ms), run(), () => {}) : fixed.after(ms, run),
    random: () => 0.5,
  };
  let requests = 0;
  let bytes = 0;
  const settings = JSON.stringify({ success: true, result: WORKER_SETTINGS });
  const denied = JSON.stringify({ success: false, errors: [{ code: 1000, message: "simulated transient" }] });
  const transport = new MockTransport(() => {
    requests += 1;
    const transient = retry && requests % 2 === 1;
    const body = transient ? denied : settings;
    bytes += Buffer.byteLength(body);
    return respond(transient ? 503 : 200, body);
  });
  const { invoke } = createConnector({ clock, rates: new RateAccountant({ rest: Number.MAX_SAFE_INTEGER }) });
  const ports = demoPorts(transport, { journal: { append: async () => ({ auditId: "audit-1" }) } });
  return { call: () => invoke(context, inspect, ports), counts: () => ({ requests, bytes }) };
}

async function dispatch(retry: boolean) {
  const run = session(retry);
  const elapsed: number[] = [];
  let result: Result | undefined;
  for (let i = 0; i < 140; i += 1) {
    const start = performance.now();
    result = await run.call();
    assert.equal(result.status, "ok", JSON.stringify(result));
    if (i >= 40) elapsed.push((performance.now() - start) * 1000);
  }
  assert.equal(run.counts().requests, retry ? 280 : 140);
  return { result: result!, stats: { ...summary(elapsed), ...run.counts() } };
}

async function ledgerRun(count: number) {
  const folder = mkdtempSync(join(tmpdir(), "cf-efficiency-"));
  const file = join(folder, "ledger.db");
  const config = {
    contract: "gefi.cloudflare.canary.v1", enabled: true, environment: "dev",
    authorization: { ref: "benchmark-approval", approved_by: "owner", starts_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-01T12:00:00Z" },
    account_id: account, zone_ids: [], operations: [operation],
    limits: { requests: count, retries_per_call: 0, timeout_ms: 5000, response_bytes: 4096 },
  };
  const request: ProviderRequest = {
    operationId: operation, method: "GET", audience: "rest", body: null, headers: { authorization: "Bearer mock-benchmark-only" },
    url: `https://api.cloudflare.com/client/v4/accounts/${account}/workers/scripts/a/settings`,
  };
  const elapsed: number[] = [];
  let sends = 0;
  const started = performance.now();
  const ledger = new SqliteCanaryLedger(file);
  try {
    ledger.open(config, "mock", () => true);
    const remote = new RemoteReads(config, {
      integration: "mock", fetch: async () => { sends += 1; return respond(200, "{}"); },
    }, new ManualClock(), ledger);
    for (let i = 0; i < count; i += 1) {
      const start = performance.now();
      const answer = await remote.send(request, new AbortController().signal);
      for await (const _ of answer.body) { /* measure full settlement */ }
      elapsed.push((performance.now() - start) * 1000);
    }
    await assert.rejects(remote.send(request, new AbortController().signal), { reason: "budget_exhausted" });
    assert.equal(sends, count);
    assert.deepEqual(remote.evidence.requests.map((row) => row.reservation), Array.from({ length: count }, (_, i) => i + 1));
    return { ...summary(elapsed), sends, fileBytes: statSync(file).size, elapsedMs: Math.round(performance.now() - started) };
  } finally {
    ledger.close();
    rmSync(folder, { recursive: true, force: true });
  }
}
const straight = await dispatch(false);
const retried = await dispatch(true);
let hits = 0;
const ids = [...OPERATIONS.keys(), "not-reviewed"];
let offset = 0;
const lookup = sample(1000, () => {
  if (OPERATIONS.get(ids[offset++ % ids.length]!)) hits += 1;
}, 100);
assert.ok(hits > 0);
function guard(size: number) {
  const resources = Array.from({ length: size }, (_, i) => ({
    ...RESOURCES[4]!, ref: `db-p${i}`, nativeId: `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`,
  }));
  const host = demoContext({ resources: [...RESOURCES, ...resources] });
  const result = { label: "synthetic catalogue", revision: "a1b2c3d4".repeat(8) };
  return { resources: size, ...sample(1000, () => assertSafe(result, host)) };
}
console.log(JSON.stringify({
  integration: "mock", node: process.version, operationCount: OPERATIONS.size, lookup,
  validation: sample(3000, () => TOOLS.cf_inspect.input.parse(inspect.input)),
  serialization: sample(3000, () => canonical(straight.result)),
  pythonEnvelope: sample(3000, () => resultToGefi(straight.result, facts)),
  guard: [guard(1000), guard(10000)],
  noRetry: straight.stats, retry: retried.stats,
  durable: [await ledgerRun(50), await ledgerRun(500)],
}, null, 2));
