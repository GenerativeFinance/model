/** Run from connectors/cloudflare with Node 22: node tests/D/bench-restore.ts 100 1000. integration: mock */
import assert from "node:assert/strict";
import { digest } from "../../plans/core.ts";
import { Journal, MemoryStore } from "../../release/journal.ts";
import { reconcile, RestoreGate, type Situation } from "../../release/restore.ts";

class CountingStore extends MemoryStore {
  reads = 0;
  override get(key: string): string | null {
    this.reads++;
    return super.get(key);
  }
}

const at = "2026-01-01T00:00:00Z";
const place = { project: "demo-gefi", environment: "dev", account: "acct-a" };
for (const count of process.argv.slice(2).map(Number)) {
  assert.ok(Number.isSafeInteger(count) && count > 0);
  const store = new CountingStore();
  const journal = new Journal(store);
  for (let index = 0; index < count; index++) {
    const job = digest(["synthetic release", index]);
    const entry = { at, reason: "synthetic", step: null, change: null, facts: {} } as const;
    journal.append(job, { ...entry, from: null, to: "planned" });
    journal.append(job, { ...entry, from: "planned", to: "failed" });
  }
  const gate = new RestoreGate(new MemoryStore(), place);
  const situation = (epoch: number): Situation => ({
    ...place, journal, evidence: () => null, trusted: new Set(), journals: {},
    approvals: digest(["approval checkpoint", epoch]), authority: { epoch: () => epoch, revoked: () => false },
    sights: [{ ref: "ref-queue", kind: "queue", usable: true, observedAt: at, snapshot: digest("scan"), state: digest("state"), versions: [], active: [] }],
  });
  const noted = gate.note(situation(1), at);
  const runs = 7;
  const measured = [];
  let reads = 0;
  let previousDigest: string | null = null;
  for (let run = 0; run < runs; run++) {
    store.reads = 0;
    const start = performance.now();
    const result = reconcile(situation(2), noted, 1);
    measured.push(performance.now() - start);
    reads += store.reads;
    assert.equal(result.outcome, "accepted");
    assert.equal(result.digest, previousDigest ?? result.digest);
    previousDigest = result.digest;
  }
  measured.sort((a, b) => a - b);
  console.log(JSON.stringify({ integration: "mock", node: process.version, jobs: count, receipts: count * 2, runs, p50Ms: measured[Math.floor(runs / 2)], p95Ms: measured.at(-1), storeReadsPerRun: reads / runs }));
}
