/** Work package 6: correctness and cost of the inventory on a large synthetic estate. Used by `scale.test.ts` and `bench.ts`. */
import { compareSnapshots } from "../../inventory/drift.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { workersDependingOn } from "../../inventory/impact.ts";
import { Inventory, type Card, type Result } from "../../inventory/query.ts";
import { graphProblems, parseSnapshot, type Snapshot } from "../../inventory/snapshot.ts";
import type { ResourceKind } from "../../inventory/types.ts";
import { allowAll, CANARY, fail, fixedClock, ok, scan, seeded, shuffled } from "./cloud.ts";
import { buildWorld, worldId, type World } from "./world.ts";

export interface Report {
  readonly [name: string]: number | string | Readonly<Record<string, number>>;
}

const inventory = (snapshot: Snapshot, profile = "reader", key = 1): Inventory =>
  new Inventory({ snapshot, profile, policy: allowAll, clock: fixedClock(), maxAgeMs: 3_600_000, cursorKey: Buffer.alloc(32, key) });
export const keysOf = (snapshot: Snapshot): string[] => snapshot.nodes.filter((node) => node.identity === "provider").map((node) => `${node.kind}|${node.account}|${node.kind === "account" ? node.account : node.label}`).sort();
export const spread = (times: number[]): Record<string, number> => {
  times.sort((a, b) => a - b);
  const at = (share: number): number => Number((times[Math.min(times.length - 1, Math.floor(times.length * share))] ?? 0).toFixed(3));
  return { p50: at(0.5), p95: at(0.95), p99: at(0.99), max: at(1) };
};
export async function timed<T>(times: number[], work: () => T | Promise<T>): Promise<T> {
  const start = performance.now();
  const value = await work();
  times.push(performance.now() - start);
  return value;
}
export function difference(expected: readonly string[], found: readonly string[]): { missing: number; surplus: number } {
  const counts = new Map<string, number>();
  for (const key of expected) counts.set(key, (counts.get(key) ?? 0) + 1);
  for (const key of found) counts.set(key, (counts.get(key) ?? 0) - 1);
  let missing = 0;
  let surplus = 0;
  for (const count of counts.values()) if (count > 0) missing += count; else surplus -= count;
  return { missing, surplus };
}
async function everyPage(read: (cursor: string | undefined) => Promise<Result<readonly Card[]>>): Promise<{ refs: string[]; pages: number }> {
  const refs: string[] = [];
  let cursor: string | undefined;
  let pages = 0;
  do {
    const answer = await read(cursor);
    if (answer.status === "error") throw new Error(answer.error.code);
    refs.push(...answer.data.map((item) => item.ref));
    cursor = answer.nextCursor ?? undefined;
    pages += 1;
  } while (cursor !== undefined);
  return { refs, pages };
}

export async function evaluate(rounds: { readonly walks: number; readonly negatives: number; readonly faultRounds: number }): Promise<Report> {
  const world = buildWorld();
  const report: Record<string, Report[string]> = {};
  const before = heap();
  const scanTime: number[] = [];
  const first = await timed(scanTime, () => scan(world));
  const { snapshot, stats } = first;
  report["heap_mib_scan"] = Number(((heap() - before) / 1_048_576).toFixed(1));
  const text = JSON.stringify(snapshot);
  Object.assign(report, { resources: world.ledger.length, nodes: snapshot.nodes.length, edges: snapshot.edges.length, accounts: world.scope.accounts.length, provider_calls: stats.calls, provider_bytes: stats.bytes, snapshot_bytes: Buffer.byteLength(text), scan_ms: Math.round(scanTime[0] ?? 0) });

  // Completeness, duplicates and leakage.
  const { missing, surplus } = difference(world.ledger, keysOf(snapshot));
  Object.assign(report, { missing, surplus, duplicate_refs: snapshot.nodes.length - new Set(snapshot.nodes.map((node) => node.ref)).size, graph_problems: graphProblems(snapshot).length, foreign_leaks: leaks(text, world) });
  // Another page size and another order have to give the same graph.
  const other = buildWorld(undefined, 37);
  const random = seeded(7);
  for (const { id } of other.scope.accounts) for (const operation of ["d1.list", "queues.list", "pages.projects"] as const) other.cloud.list(operation, id, shuffled(other.cloud.rows(operation, id), random));
  const again = await scan(other);
  report["repeat_differences"] = difference(snapshot.nodes.map((node) => `${node.ref}|${node.revision}`), again.snapshot.nodes.map((node) => `${node.ref}|${node.revision}`)).missing;

  // Lists and cursors.
  const reader = inventory(snapshot);
  let listErrors = 0;
  let pages = 0;
  for (const kind of new Set(snapshot.nodes.map((node) => node.kind))) {
    for (const limit of [100, 37]) {
      const found = await everyPage((cursor) => reader.list({ kind, limit, ...(cursor === undefined ? {} : { cursor }) }));
      pages += found.pages;
      const { missing: lost, surplus: extra } = difference(snapshot.nodes.filter((node) => node.kind === kind).map((node) => node.ref), found.refs);
      listErrors += lost + extra;
    }
  }
  Object.assign(report, { list_pages: pages, pagination_errors: listErrors });

  // Search against a plain filter over the same nodes.
  const searchTime: number[] = [];
  let searchErrors = 0;
  const prefixes = ["app-00", "svc-0001", "h1.", "SITE-1", "h59.two.prod", "zzz", ".*", "%", "app-0119"];
  const kinds: ResourceKind[] = ["worker", "d1_database", "dns_record", "route", "pages_project"];
  for (const prefix of prefixes) {
    const refs: string[] = [];
    let cursor: string | undefined;
    do {
      const answer = await timed(searchTime, () => reader.search({ kinds, text: prefix, ...(cursor === undefined ? {} : { cursor }) }));
      if (answer.status === "error") throw new Error(answer.error.code);
      refs.push(...answer.data.map((item) => item.ref));
      cursor = answer.nextCursor ?? undefined;
    } while (cursor !== undefined);
    const expected = snapshot.nodes.filter((node) => kinds.includes(node.kind) && node.label.toLowerCase().startsWith(prefix.toLowerCase())).map((node) => node.ref);
    const { missing: lost, surplus: extra } = difference(expected, refs);
    searchErrors += lost + extra;
  }
  Object.assign(report, { search_errors: searchErrors, search_ms: spread(searchTime) });

  // Walks. The answer to "who uses this database" is known from the ledger.
  const graph = new ResourceGraph(snapshot);
  const databases = snapshot.nodes.filter((node) => node.kind === "d1_database");
  const direct = new Map<string, string[]>();
  for (const [key, names] of world.databasesOf) {
    const [account, worker] = key.split("|") as [string, string];
    for (const name of names) direct.set(`${account}|${name}`, [...(direct.get(`${account}|${name}`) ?? []), worker]);
  }
  const walkTime: number[] = [];
  const impactTime: number[] = [];
  let walkErrors = 0;
  for (let index = 0; index < rounds.walks; index += 1) {
    const node = databases[Math.floor(random() * databases.length)]!;
    await timed(walkTime, () => reader.traverse({ ref: node.ref, direction: "in", maxDepth: 8 }));
    const answer = await timed(impactTime, () => workersDependingOn(graph, node.ref));
    const found = new Set(answer.items.map((item) => item.resource.label));
    for (const worker of direct.get(`${node.account}|${node.label}`) ?? []) if (!found.has(worker)) walkErrors += 1;
    if (answer.items.some((item) => item.resource.account !== node.account)) walkErrors += 1;
  }
  Object.assign(report, { walk_errors: walkErrors, walk_ms: spread(walkTime), impact_ms: spread(impactTime) });

  // Comparison: 60 known changes, then a snapshot with nothing changed.
  const changed = buildWorld();
  const [{ id: account } = { id: "" }] = changed.scope.accounts;
  changed.cloud.rows("d1.list", account).splice(90, 10);
  changed.cloud.rows("kv.list", account).splice(80, 20, ...Array.from({ length: 20 }, (_, index) => ({ id: worldId(`new${index}`), title: `new-${index}` })));
  for (const row of changed.cloud.rows("r2.list", account).slice(0, 10)) row["storage_class"] = "InfrequentAccess";
  const next = (await scan(changed)).snapshot;
  const compareTime: number[] = [];
  const drift = await timed(compareTime, () => compareSnapshots(snapshot, next));
  const counts = [drift.added.length, drift.removed.length, drift.changed.length];
  const still = await timed(compareTime, () => compareSnapshots(snapshot, again.snapshot));
  Object.assign(report, {
    drift_errors: Math.abs((counts[0] as number) - 20) + Math.abs((counts[1] as number) - 30) + Math.abs((counts[2] as number) - 10) + still.added.length + still.removed.length + still.changed.length,
    compare_ms: Number(Math.max(...compareTime).toFixed(1)),
  });

  // Broken and partial scans may hide resources. They may never delete one.
  let falseRemovals = 0;
  let claimedComplete = 0;
  let broken = 0;
  for (let round = 0; round < rounds.faultRounds; round += 1) {
    const partial = buildWorld();
    const chance = seeded(100 + round);
    partial.cloud.fault = () => {
      if (chance() > 0.05) return undefined;
      broken += 1;
      const pick = Math.floor(chance() * 6);
      return pick === 0 ? "throw" : pick === 1 ? fail("denied") : pick === 2 ? fail("timeout") : pick === 3 ? ok("<html>") : pick === 4 ? ok([{ unexpected: CANARY }, null, 7]) : ok([], { totalCount: 500 });
    };
    const damaged = (await scan(partial)).snapshot;
    const result = compareSnapshots(snapshot, damaged);
    falseRemovals += result.removed.length + result.edges.filter((edge) => edge.change === "removed").length;
    if (graphProblems(damaged).length > 0) claimedComplete += 1;
    for (const cell of damaged.cells) {
      if (cell.state !== "complete") continue;
      const wanted = snapshot.nodes.filter((node) => node.cell === cell.id).length;
      if (damaged.nodes.filter((node) => node.cell === cell.id).length < wanted) claimedComplete += 1;
    }
    falseRemovals += leaks(JSON.stringify(damaged), partial);
  }
  Object.assign(report, { broken_responses: broken, false_removals: falseRemovals, false_complete: claimedComplete });

  report["negative_cases"] = rounds.negatives;
  report["cross_scope_answers"] = await negatives(world, snapshot, rounds.negatives);
  const parseTime: number[] = [];
  await timed(parseTime, () => parseSnapshot(text));
  report["parse_ms"] = Math.round(parseTime[0] ?? 0);
  return report;
}

function leaks(text: string, world: World): number {
  return world.foreign.filter((name) => text.includes(name)).length + world.scope.accounts.filter(({ id }) => text.includes(id)).length;
}

/** Foreign, forged, damaged and replayed requests. Counts the ones that got any data. */
async function negatives(world: World, snapshot: Snapshot, count: number): Promise<number> {
  const random = seeded(99);
  const mine = inventory(snapshot);
  const foreignScope = { ...world.scope, project: "other-demo" };
  const foreign = (await scan({ ...world, scope: foreignScope })).snapshot;
  const theirs = inventory(foreign, "reader", 2);
  const cursor = await theirs.list({ kind: "worker", limit: 5 });
  const stolen = cursor.status === "error" ? "" : (cursor.nextCursor ?? "");
  let answered = 0;
  for (let index = 0; index < count; index += 1) {
    const node = foreign.nodes[Math.floor(random() * foreign.nodes.length)]!;
    const attempts = [
      () => mine.inspect({ ref: node.ref }),
      () => mine.traverse({ ref: node.ref, direction: index % 2 === 0 ? "in" : "out" }),
      () => mine.list({ kind: "binding", parentRef: node.ref }),
      () => mine.list({ kind: "worker", limit: 5, cursor: stolen }),
      () => mine.inspect({ ref: `ref_${node.ref.slice(5)}0` }),
    ];
    const answer = await (attempts[index % attempts.length] as () => Promise<Result<unknown>>)();
    if (answer.status !== "error" || JSON.stringify(answer).includes(node.label)) answered += 1;
  }
  const found = await mine.search({ kinds: ["worker", "d1_database", "queue"], text: CANARY.slice(0, 6) });
  if (found.status === "error" || found.data.length > 0) answered += 1;
  return answered;
}

function heap(): number {
  globalThis.gc?.();
  return process.memoryUsage().heapUsed;
}
