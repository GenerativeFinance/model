/** `node --expose-gc tests/C/bench-inventory-capacity.ts 1000 10000 50000 100000` runs offline. */
import assert from "node:assert/strict";
import { copyFileSync, mkdtempSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { HistoryArchive } from "../../inventory/archive.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { dependentsOf } from "../../inventory/impact.ts";
import { runIncrement } from "../../inventory/increment.ts";
import { Inventory } from "../../inventory/query.ts";
import { adaptersWith, allowAll, denyWhen, EPOCH, fixedClock, scan, seeded } from "./cloud.ts";
import { spread } from "./evaluate.ts";
import { buildWorld } from "./world.ts";

const ms = (start: number): number => Math.round((performance.now() - start) * 100) / 100;
const mib = (bytes: number): number => Math.round(bytes / 1048576 * 10) / 10;
const HOUR = 3600000;
const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
const options = { maxAgeMs: 24 * HOUR };
const heap = (gc: boolean): number => {
  if (gc) (globalThis as { gc?: () => void }).gc?.();
  return mib(process.memoryUsage().heapUsed);
};

for (const target of process.argv.slice(2).map(Number)) {
  assert.ok(Number.isSafeInteger(target) && target >= 1000 && target <= 100000);
  const size = (n: number): number => Math.max(1, Math.round(n * target / 50000));
  const world = buildWorld({ workers: size(600), stores: size(500), records: size(1000), routes: size(300), pages: size(100) });
  const folder = mkdtempSync(join(tmpdir(), "gefi-inventory-capacity-"));
  const path = join(folder, "inventory.sqlite");
  const backup = join(folder, "backup.sqlite");
  try {
    const heap_before_scan_mib = heap(true);
    let t = performance.now();
    const { snapshot, stats } = await scan(world);
    const scan_ms = ms(t);
    const heap_after_scan_mib = heap(true);
    t = performance.now();
    const graph = new ResourceGraph(snapshot);
    const graph_ms = ms(t);
    const heap_with_graph_mib = heap(true);
    const account = world.scope.accounts[0]!;
    const stores = snapshot.nodes.filter((node) => node.kind === "d1_database" && node.account === account.alias);
    const random = seeded(23);
    const refs = Array.from({ length: 60 }, () => stores[Math.floor(random() * stores.length)]!.ref);
    const inventory = new Inventory({ snapshot, profile: world.scope.profile, policy: denyWhen((request) => request.kind === "pages_project"),
      clock: fixedClock(EPOCH), maxAgeMs: options.maxAgeMs, cursorKey: Buffer.alloc(32, 1) });
    const reverse = [], scoped = [];
    let findings = 0;
    for (const ref of refs) {
      t = performance.now();
      findings += dependentsOf(graph, ref).items.length;
      reverse.push(performance.now() - t);
      t = performance.now();
      const answer = await inventory.traverse({ ref, direction: "in", maxDepth: 3 });
      if (answer.status === "error") throw new Error(answer.error.code);
      assert.ok(answer.data.visits.every((row) => row.resource.account === account.alias && row.resource.kind !== "pages_project"));
      scoped.push(performance.now() - t);
    }
    const archive = new HistoryArchive(path, options);
    archive.append(snapshot);
    let current = snapshot;
    let increment_calls = 0;
    const increments = [], appends = [];
    for (const step of [1, 2]) {
      const row = world.cloud.rows("d1.list", account.id)[step - 1]!;
      row["jurisdiction"] = "eu";
      t = performance.now();
      const increment = await runIncrement({ scope: world.scope, provider: world.cloud, policy: allowAll, clock: fixedClock(EPOCH + step * HOUR),
        integration: "mock", base: current, accounts: [account.alias] }, adaptersWith());
      increments.push(ms(t));
      current = increment.snapshot;
      increment_calls += increment.stats.calls;
      t = performance.now();
      archive.append(current);
      appends.push(ms(t));
    }
    archive.close();
    copyFileSync(path, backup);
    const ref = refs[0]!;
    const floorSize = Number(process.env["CAPACITY_REVOCATIONS"] ?? 1);
    assert.ok(Number.isSafeInteger(floorSize) && floorSize > 0 && floorSize < stores.length);
    const otherRefs = stores.filter((store) => store.ref !== ref).slice(0, floorSize - 1).map((store) => store.ref);
    const revoked = new Set([ref, ...otherRefs]);
    const floor = [...revoked].map((item) => ({ subject: { ref: item }, at: at(3) }));
    t = performance.now();
    const restored = new HistoryArchive(backup, { ...options, expectedHead: archive.head, floor });
    const restore_ms = ms(t);
    t = performance.now();
    assert.equal(restored.history.stateAt(ref, at(0)).status, "not_recorded");
    const retained = stores.find((store) => !revoked.has(store.ref))!.ref;
    assert.equal(restored.history.stateAt(retained, at(0)).status, "present");
    const first_historical_lookup_ms = ms(t);
    const historical = [];
    for (const [index, item] of refs.entries()) {
      t = performance.now();
      assert.equal(restored.history.stateAt(item, at(index % 3)).status, revoked.has(item) ? "not_recorded" : "present");
      historical.push(performance.now() - t);
    }
    const heap_after_restore_mib = heap(true);
    restored.close();
    console.log(JSON.stringify({ integration: "mock", node: process.version, target, resources: snapshot.nodes.length, edges: snapshot.edges.length,
      snapshot: snapshot.digest, head: current.digest, findings, revocations: revoked.size, scan_calls: stats.calls, increment_calls, scan_ms, graph_ms,
      scoped_ms: spread(scoped), reverse_ms: spread(reverse), increment_ms: increments, append_ms: appends, restore_ms, first_historical_lookup_ms,
      historical_ms: spread(historical), archive_mib: mib(statSync(path).size), heap_before_scan_mib, heap_after_scan_mib, heap_with_graph_mib, heap_after_restore_mib,
      process_peak_rss_mib: mib(process.resourceUsage().maxRSS * 1024) }));
  } finally {
    rmSync(folder, { recursive: true, force: true });
  }
}
