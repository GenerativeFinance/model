/** Run one size per process: node --expose-gc tests/C/bench-relationships.ts 10000 (or 100000). integration: mock */
import assert from "node:assert/strict";
import { compareSnapshots } from "../../inventory/drift.ts";
import { fingerprint, refFor } from "../../inventory/identity.ts";
import { Inventory } from "../../inventory/query.ts";
import { sealSnapshot } from "../../inventory/snapshot.ts";
import type { ResourceEdge, ResourceNode } from "../../inventory/types.ts";
import { EPOCH, find, fixedClock, scan, scopeA } from "./cloud.ts";

const scale = Number(process.argv[2]);
assert.ok(Number.isSafeInteger(scale) && scale >= 100);
const { snapshot: sample } = await scan();
const worker = find(sample, "worker");
const binding = find(sample, "binding", "QUEUE");
const link = sample.edges.find((edge) => edge.from === worker.ref && edge.to === binding.ref && edge.kind === "has_binding")!;
const { schema: _schema, digest: _digest, contentDigest: _content, ...body } = sample;
const bindings: ResourceNode[] = [];
const edges: ResourceEdge[] = [];
for (let index = 0; index < scale; index += 1) {
  const label = `synthetic-binding-${String(index).padStart(6, "0")}`;
  const ref = refFor({ project: sample.project, account: binding.account, env: binding.env, zone: null, identity: "provider", kind: "binding", id: label });
  bindings.push({ ...binding, ref, label, revision: fingerprint("binding", label, binding.attrs) });
  edges.push({ ...link, to: ref });
}
const snapshot = sealSnapshot({ ...body, nodes: [worker, ...bindings], edges, unresolved: [], gaps: [], cells: sample.cells.filter((cell) => [worker.cell, binding.cell].includes(cell.id)) });
assert.equal(snapshot.edges.length, scale);
let calls = 0;
const startIndex = performance.now();
const inventory = new Inventory({ snapshot, profile: "bench", cursorKey: Buffer.alloc(32, 1), clock: fixedClock(), maxAgeMs: 60_000, policy: {
  authorize: (request) => { calls += 1; return { allow: request.project === snapshot.project && request.account === worker.account }; },
} });
const indexMs = performance.now() - startIndex;

const startWalk = performance.now();
const walked = inventory.graph.dependencies(worker.ref);
assert.equal(walked.visits.length, scale);
assert.equal(walked.truncated, false);
assert.deepEqual(walked.visits.at(-1)?.path.map(({ kind }) => kind), ["has_binding"]);
const walkMs = performance.now() - startWalk;

const starts = bindings.map(({ ref }) => ref);
const startReverse = performance.now();
const startReverseCpu = process.cpuUsage();
const reverse = inventory.graph.dependents(starts);
const reverseMs = performance.now() - startReverse;
const reverseCpu = cpuMs(startReverseCpu);
assert.deepEqual(reverse.visits.map(({ node, depth }) => [node.ref, depth]), [[worker.ref, 1]]);
assert.equal(reverse.visits[0]?.path[0]?.to, starts[0]);

const bounded = [];
const boundedCpu = [];
const visitLimit = Math.min(scale, 1_000);
let boundedChecks = 0;
let boundedGaps: readonly string[] = [];
for (let index = 0; index < 7; index += 1) {
  calls = 0;
  const start = performance.now();
  const startCpu = process.cpuUsage();
  const result = await inventory.traverse({ ref: worker.ref, direction: "out", edges: ["has_binding"] });
  bounded.push(performance.now() - start);
  boundedCpu.push(cpuMs(startCpu));
  assert.ok(result.status !== "error");
  assert.equal(result.data.visits.length, visitLimit);
  assert.equal(calls, visitLimit + 1);
  boundedChecks = calls;
  boundedGaps = result.gaps.map(({ code }) => code);
}
const boundedCold = bounded[0];
const boundedMedian = warmMedian(bounded);
const boundedCpuMedian = warmMedian(boundedCpu);

function cpuMs(start: NodeJS.CpuUsage): number {
  const { user, system } = process.cpuUsage(start);
  return (user + system) / 1_000;
}

function warmMedian(samples: readonly number[]): number {
  const warm = samples.slice(1).sort((a, b) => a - b);
  return (warm[2]! + warm[3]!) / 2;
}

calls = 0;
const coldStart = performance.now();
const request = { kinds: ["binding"], text: "synthetic-binding-", limit: 50 } as const;
const first = await inventory.search(request);
const coldSearchMs = performance.now() - coldStart;
assert.ok(first.status === "ok" && first.complete && first.nextCursor !== null && first.data.length === 50);
const coldChecks = calls;
const warm = { listMs: 0, searchMs: 0, listChecks: 0, searchChecks: 0 };
const samples = 5;
for (let index = 0; index < samples; index += 1) {
  calls = 0;
  let start = performance.now();
  const listed = await inventory.list({ kind: "binding", limit: 50 });
  warm.listMs += performance.now() - start;
  warm.listChecks += calls;
  assert.ok(listed.status === "ok" && listed.complete && listed.nextCursor !== null);
  assert.deepEqual(listed.data.map(({ ref }) => ref), first.data.map(({ ref }) => ref));

  calls = 0;
  start = performance.now();
  const next = await inventory.search({ ...request, cursor: first.nextCursor });
  warm.searchMs += performance.now() - start;
  warm.searchChecks += calls;
  assert.ok(next.status === "ok" && next.complete);
  assert.deepEqual(next.data.map(({ ref }) => ref), bindings.slice(50, 100).map(({ ref }) => ref));
}

const missing = bindings.at(-1)!;
const later = sealSnapshot({
  ...body, createdAt: new Date(EPOCH + 1_000).toISOString(),
  nodes: [worker, ...bindings.slice(0, -1)], edges: edges.slice(0, -1), unresolved: [], gaps: [],
  cells: snapshot.cells.map((cell) => cell.id === binding.cell ? { ...cell, state: "partial" } : cell),
});
const startDrift = performance.now();
const drift = compareSnapshots(snapshot, later);
const driftMs = performance.now() - startDrift;
assert.deepEqual(drift.unknown.map(({ ref }) => ref), [missing.ref]);
assert.equal(drift.removed.length, 0);
assert.deepEqual(drift.edges.map(({ change }) => change), ["unknown"]);

const { snapshot: foreign } = await scan({ scope: scopeA({ project: "foreign-project" }) });
const foreignRef = find(foreign, "worker").ref;
const unknownRef = `ref_${"0".repeat(40)}`;
assert.deepEqual(await inventory.inspect({ ref: foreignRef }), await inventory.inspect({ ref: unknownRef }));
console.log(JSON.stringify({
  integration: "mock", node: process.version, relationships: scale, page_size: 50, warm_samples: samples,
  index_ms: indexMs, walk_ms: walkMs, reverse_walk_ms: reverseMs, reverse_walk_cpu_ms: reverseCpu,
  bounded_traverse_cold_ms: boundedCold, bounded_traverse_warm_median_ms: boundedMedian, bounded_traverse_warm_cpu_median_ms: boundedCpuMedian, bounded_traverse_policy_checks: boundedChecks, bounded_traverse_gaps: boundedGaps,
  drift_ms: driftMs, cold_search_ms: coldSearchMs, cold_policy_checks: coldChecks,
  warm_list_ms: warm.listMs / samples, warm_search_ms: warm.searchMs / samples,
  warm_list_policy_checks: warm.listChecks / samples, warm_search_policy_checks: warm.searchChecks / samples,
  peak_rss_mib: process.resourceUsage().maxRSS / 1024,
}));
