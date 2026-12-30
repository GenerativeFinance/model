/** Synthetic local benchmark. Pass the Cloudflare connector directory from a baseline worktree. */
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { pathToFileURL } from "node:url";
import { MonitorStore } from "../../automation/store.ts";
import type { Receipt } from "../../automation/engine.ts";
import { anomalies, HOURLY } from "../../cost/analysis.ts";
import { DAY, HOUR, digest } from "../../metrics/basics.ts";

const root = process.argv[2];
if (!root) throw new Error("Pass the connector directory of a baseline worktree");
const beforeStore: typeof import("../../automation/store.ts") = await import(pathToFileURL(resolve(root, "automation/store.ts")).href);
const beforeCost: typeof import("../../cost/analysis.ts") = await import(pathToFileURL(resolve(root, "cost/analysis.ts")).href);
const owner = { project: "bench", env: "dev" }, runbook = "retry_inventory_read";
const now = Date.UTC(2026, 0, 1), folder = mkdtempSync(join(tmpdir(), "shadow-bench-"));
const round = (ms: number): number => Math.round(ms * 1000) / 1000;
const stats = (times: number[]) => {
  const sorted = times.sort((a, b) => a - b);
  return { p50: round(sorted[Math.ceil(sorted.length * 0.5) - 1]!), p95: round(sorted[Math.ceil(sorted.length * 0.95) - 1]!) };
};

async function history(receipts: number) {
  const path = join(folder, `${receipts}.db`);
  new MonitorStore(path, owner).close();
  const targets = 50;
  // Seed the current schema in one transaction. Timings cover public reads after reopening and full verification.
  const seed = new DatabaseSync(path);
  try {
    seed.exec("BEGIN");
    const insert = seed.prepare("INSERT INTO receipts (digest, id, runbook, target, at, result, fence, body, chain) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)");
    let head = "start";
    for (let i = 0; i < receipts; i += 1) {
      const body: Omit<Receipt, "digest"> = {
        id: `r${i}`, request: digest(i), at: now - receipts + i, runbook, target: `worker-${i % targets}`,
        mode: "observe", decision: null, result: "refused", reason: "observe_only", fence: null, calls: 0, escalate: false,
      };
      const receipt = digest(body);
      head = digest({ before: head, receipt });
      insert.run(receipt, body.id, runbook, body.target, body.at, body.result, null, JSON.stringify(body), head);
    }
    const insertTarget = seed.prepare("INSERT INTO places VALUES (?, ?, ?)");
    for (let i = 0; i < targets; i += 1) insertTarget.run(runbook, `worker-${i}`, receipts / targets);
    seed.prepare("UPDATE anchor SET head = ?, kept = ?").run(head, receipts);
    seed.exec("COMMIT");
  } finally { seed.close(); }
  const stores = [new beforeStore.MonitorStore(path, owner), new MonitorStore(path, owner)];
  try {
    const times: [number[], number[]] = [[], []], cold: number[] = [];
    for (let i = 0; i < 61; i += 1) {
      const request = `r${i}`, target = `worker-${i % targets}`;
      const results: string[] = [];
      for (const variant of i % 2 === 0 ? [0, 1] : [1, 0]) {
        const start = performance.now();
        const rows = await stores[variant]!.past(request, runbook, target, now - DAY);
        const elapsed = performance.now() - start;
        if (i === 0) cold[variant] = round(elapsed);
        else times[variant]!.push(elapsed);
        assert.equal(rows.length, receipts / targets);
        results[variant] = digest(rows.map((r) => r.digest));
      }
      assert.equal(results[0], results[1]);
    }
    const verifyMs = stores.map((store) => {
      const start = performance.now();
      assert.deepEqual(store.verify(), { receipts, dropped: 0 });
      return round(performance.now() - start);
    });
    return { receipts, targets, bytes: statSync(path).size, samples: 60, coldMs: cold, warmMs: times.map(stats), verifyMs };
  } finally { for (const store of stores) store.close(); }
}

function sparseUsage() {
  const samples = Array.from({ length: 1_000 }, (_, i) => ({ at: now - (1_000 - i) * 90 * DAY, value: 100 + i % 11 }));
  const window = { from: now - HOUR, to: now + HOUR };
  samples.push({ at: now, value: 20_000 });
  const expected = beforeCost.anomalies(samples, HOURLY, window);
  assert.equal(expected.found.length, 1);
  const times: [number[], number[]] = [[], []];
  const implementations = [beforeCost.anomalies, anomalies];
  for (let i = 0; i < 12; i += 1) {
    for (const variant of i % 2 === 0 ? [0, 1] : [1, 0]) {
      const start = performance.now();
      const actual = implementations[variant]!(samples, HOURLY, window);
      times[variant]!.push(performance.now() - start);
      assert.deepEqual(actual, expected);
    }
  }
  return { samples: samples.length, measurements: 12, ms: times.map(stats), result: expected };
}

try {
  const histories = [];
  for (const size of [1_000, 10_000, 100_000]) histories.push(await history(size));
  process.stdout.write(`${JSON.stringify({ status: "simulated", order: ["baseline", "candidate"], node: process.version, histories, sparseUsage: sparseUsage() }, null, 2)}\n`);
} finally { rmSync(folder, { recursive: true }); }
