/** Paired synthetic pagination and long-history durability benchmark. No network or provider credentials. */
import assert from "node:assert/strict";
import { hash } from "node:crypto";
import { mkdtempSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { createConnector, digest, REGISTRY_DIGEST } from "../../../index.ts";
import type { Json, ProviderRequest } from "../../../index.ts";
import { ACCOUNT_ID, common, demoContext, demoPorts, ManualClock, MockTransport, ok, respond, RESOURCES } from "../../../testing.ts";
import { SqliteCanaryLedger } from "../../../transport/canary-store.ts";
import { RemoteReads } from "../../../transport/remote.ts";

const operation = "workers.settings.get";
const at = "2026-01-01T00:00:00Z";
const expires = "2026-01-01T01:00:00Z";
const checksum = (object: object) => hash("sha256", JSON.stringify(Object.entries(object).sort(([a], [b]) => a < b ? -1 : 1)));
const request: ProviderRequest = {
  operationId: operation, method: "GET", audience: "rest", headers: { authorization: "Bearer mock-benchmark-only" }, body: null,
  url: `https://api.cloudflare.com/client/v4/accounts/${ACCOUNT_ID}/workers/scripts/a/settings`,
};

function summary(samples: number[]) {
  const values = samples.toSorted((a, b) => a - b);
  const p = (fraction: number) => Number(values[Math.ceil(values.length * fraction) - 1]!.toFixed(3));
  return { samples: values.length, p50Ms: p(0.5), p95Ms: p(0.95) };
}

async function paging() {
  const provisioned = Array.from({ length: 60 }, (_, i) => ({
    ...RESOURCES[4]!, ref: `db-p${i}`, nativeId: `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`,
  }));
  const cases = { tool: "cf_list", input: { ...common(), kind: "d1_database", page: { limit: 100 } } };
  const host = demoContext({ resources: [...RESOURCES, ...provisioned] });
  const samples = [];
  let sent = 0;
  let bytes = 0;
  for (let iteration = 0; iteration < 55; iteration += 1) {
    const transport = new MockTransport((request) => {
      const query = new URL(request.url).searchParams;
      const page = Number(query.get("page") ?? 1);
      const size = Math.min(25, Number(query.get("per_page")));
      const last = Math.ceil(provisioned.length / size);
      const rows = provisioned.slice((page - 1) * size, page * size).map(({ nativeId }) => ({ uuid: nativeId }));
      const body = JSON.stringify({ success: true, result: rows, result_info: { page, total_pages: last } });
      if (iteration >= 5) { sent += 1; bytes += Buffer.byteLength(body); }
      return respond(200, body);
    });
    const run = createConnector({ clock: new ManualClock() });
    const started = performance.now();
    const result = await run.invoke(host, cases, demoPorts(transport));
    if (iteration >= 5) samples.push(performance.now() - started);
    assert.equal(result.status, "ok");
    assert.ok(result.status === "ok" && result.data !== null && "resources" in result.data && result.data.resources.length === 60);
  }
  return { ...summary(samples), sends: sent, bytes };
}

/** Seed the same legacy SQLite rows in both arms. One authorization never holds more than 500 requests. */
function seed(path: string, active: object, historical: number) {
  const db = new DatabaseSync(path);
  const canary = db.prepare("INSERT INTO canaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)");
  const send = db.prepare("INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)");
  db.exec("BEGIN");
  function rows(ref: string, length: number) {
    for (let reservation = 1; reservation <= length; reservation += 1) {
      const row = { ref, reservation, operation, at, outcome: "answered", status: 200, bytes: 2,
        duration_ms: 0, response_digest: "0".repeat(64), rate_remaining: null };
      send.run(ref, reservation, operation, at, row.outcome, row.status, row.bytes, row.duration_ms,
        row.response_digest, row.rate_remaining, checksum(row));
    }
  }
  for (let offset = 0; offset < historical; offset += 500) {
    const row = {
      ref: `historical-${offset}`, config: "a".repeat(64), registry: REGISTRY_DIGEST, integration: "mock",
      request_limit: 500, starts_ms: Date.parse(at), expires_ms: Date.parse(expires), stopped: "remote_disabled",
      used: Math.min(historical - offset, 500),
    };
    canary.run(row.ref, row.config, row.registry, row.integration, row.request_limit, row.starts_ms, row.expires_ms,
      row.stopped, row.used, checksum(row));
    rows(row.ref, row.used);
  }
  const row = {
    ref: "active", config: digest(active as Json), registry: REGISTRY_DIGEST, integration: "mock",
    request_limit: 500, starts_ms: Date.parse(at), expires_ms: Date.parse(expires), stopped: null, used: 450,
  };
  canary.run(row.ref, row.config, row.registry, row.integration, row.request_limit, row.starts_ms, row.expires_ms,
    row.stopped, row.used, checksum(row));
  rows(row.ref, 450);
  db.exec("COMMIT");
  db.close();
}

async function account(historical: number) {
  const folder = mkdtempSync(join(tmpdir(), "cf-stage2-"));
  const path = join(folder, "ledger");
  const config = {
    contract: "gefi.cloudflare.canary.v1", enabled: true, environment: "dev",
    authorization: { ref: "active", approved_by: "owner", starts_at: at, expires_at: expires },
    account_id: ACCOUNT_ID, zone_ids: [], operations: [operation],
    limits: { requests: 500, retries_per_call: 0, timeout_ms: 5_000, response_bytes: 4096 },
  };
  try {
    new SqliteCanaryLedger(path).close();
    seed(path, config, historical);
    const ledger = new SqliteCanaryLedger(path);
    try {
      let sent = 0;
      const remote = new RemoteReads(config, {
        integration: "mock", fetch: async () => { sent += 1; return ok({}); },
      }, new ManualClock(), ledger);
      const samples = [];
      const signal = new AbortController().signal;
      for (let attempt = 0; attempt < 50; attempt += 1) {
        const started = performance.now();
        assert.equal(remote.refusal(operation), null);
        const answer = await remote.send(request, signal);
        for await (const _ of answer.body) { /* include settlement */ }
        samples.push(performance.now() - started);
      }
      assert.equal(remote.refusal(operation), "budget_exhausted");
      await assert.rejects(remote.send(request, signal), { reason: "budget_exhausted" });
      assert.equal(sent, 50);
      assert.equal(remote.evidence.requests.length, 500);
      assert.ok(remote.evidence.requests.every((row, i) => row.reservation === i + 1 && row.outcome === "answered"));
      return { historical, ...summary(samples), sends: sent, fileBytes: statSync(path).size };
    } finally { ledger.close(); }
  } finally { rmSync(folder, { recursive: true, force: true }); }
}

console.log(JSON.stringify({
  integration: "mock", node: process.version, pagination: await paging(),
  accounting: [await account(0), await account(5_000), await account(25_000)],
}, null, 2));
