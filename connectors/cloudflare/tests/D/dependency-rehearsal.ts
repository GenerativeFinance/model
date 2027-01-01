/** Offline comparison and interruption drill for one Worker release with two binding changes. */
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import { World, Crash } from "../../release/certification/world.ts";
import { Journal, MemoryStore } from "../../release/journal.ts";
import type { Store } from "../../release/journal.ts";
import { intentOf, readJob, runLive, stepsOf } from "../../release/engine.ts";
import type { Report } from "../../release/engine.ts";
import type { Command, LiveProvider } from "../../release/provider.ts";
import type { ChangePlan, ChangeRequest } from "../../plans/plan.ts";
import type { JsonObject } from "../../plans/core.ts";

export const DB = { ref: "ref-db", kind: "d1_database", action: "update", desired: { readReplication: "auto" } } as const;
export const QUEUE = { ref: "ref-queue", kind: "queue", action: "update", desired: { name: "queue-a", retentionSeconds: 345_600, deliveryDelaySeconds: 20 } } as const;
const CREATES = [
  { ref: "ref-new-db", kind: "d1_database", action: "create", region: "eu", desired: { name: "db-new", region: "eu", readReplication: "disabled" } },
  { ref: "ref-new-bucket", kind: "r2_bucket", action: "create", region: "eu", desired: { name: "bucket-new", region: "eu", storageClass: "Standard", publicAccess: false } },
  { ref: "ref-new-queue", kind: "queue", action: "create", desired: { name: "queue-new", retentionSeconds: 345_600, deliveryDelaySeconds: 0 } },
  { ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "cache-new" } },
] as const satisfies readonly Partial<ChangeRequest>[];
export const ORDER = [DB.ref, QUEUE.ref, "ref-a", "ref-b"];
export const SCOPE = "demo-gefi dev acct-a";
export function request(world: World): readonly Partial<ChangeRequest>[] {
  return [world.deploy("worker-b", [100]), QUEUE, world.deploy("worker-a", [10, 100]), DB];
}

/** Execution uses the same explicit order in both revisions. Only the interpretation sweep omits these edges. */
function executionRequest(world: World, createResources: boolean): readonly Partial<ChangeRequest>[] {
  const creates = createResources ? CREATES : [];
  return [...creates, ...request(world).map((change) => change.ref === "ref-a" ? { ...change, dependsOn: [DB.ref, QUEUE.ref, ...creates.map(({ ref }) => ref)] }
    : change.ref === "ref-b" ? { ...change, dependsOn: ["ref-a"] } : change)];
}

class FaultStore implements Store {
  writes = 0;
  readonly store: Store;
  readonly nth: number;
  readonly position: "before" | "after";
  constructor(store: Store, nth = Infinity, position: "before" | "after" = "before") {
    this.store = store;
    this.nth = nth;
    this.position = position;
  }
  putOnce(key: string, value: string): boolean {
    const hit = ++this.writes === this.nth;
    if (hit && this.position === "before") throw new Crash("before persistence");
    const written = this.store.putOnce(key, value);
    if (hit) throw new Crash("after persistence");
    return written;
  }
  get(key: string) { return this.store.get(key); }
  list(folder: string) { return this.store.list(folder); }
}

function permutations<T>(items: readonly T[]): readonly (readonly T[])[] {
  if (items.length === 0) return [[]];
  return items.flatMap((first, index) => permutations(items.filter((_, offset) => offset !== index)).map((tail) => [first, ...tail]));
}

export function comparePlans() {
  const world = new World();
  const orders = permutations(request(world));
  const plans = orders.map((order) => world.plan(order.map((item) => item.desired === undefined ? item : {
    ...item, desired: Object.fromEntries(Object.entries(item.desired!).reverse()) as JsonObject,
  })));
  const expected = plans[0]!;
  const matched = plans.filter((plan) => plan.planDigest === expected.planDigest && plan.changes.map(({ ref }) => ref).join(" ") === ORDER.join(" ")).length;
  return { matched, cases: orders.length, order: expected.changes.map(({ ref }) => ref) };
}

/** Counts the actual calls. A failed health or refresh can be retried because it writes nothing to the provider. */
function observed(world: World, faultAt = Infinity, position: "before" | "after" = "before") {
  const { cloud } = world;
  const boundaries: string[] = [];
  const commands: Command[] = [];
  const around = <T>(kind: string, work: () => T): T => {
    boundaries.push(kind);
    const fault = boundaries.length === faultAt;
    if (fault && position === "before") throw new Error("interrupted before provider call");
    const answer = work();
    if (fault) throw new Error("interrupted after provider call");
    return answer;
  };
  const provider: LiveProvider = {
    simulated: true, observe: (ref) => cloud.observe(ref), named: (kind, name) => cloud.named(kind, name),
    versions: (ref) => cloud.versions(ref), uploaded: (ref, intent) => cloud.uploaded(ref, intent), madeByUs: (ref) => cloud.madeByUs(ref),
    refresh: async (ref) => { around("refresh", () => cloud.observe(ref)); },
    health: async (ref, version) => around("health", () => cloud.health(ref, version)),
    send: async (command) => { commands.push(command); return around("send", () => cloud.send(command)); },
  };
  return { provider, boundaries, commands };
}

export async function rehearse(createResources = false) {
  const referenceStore = new FaultStore(new MemoryStore());
  const reference = new World({ store: referenceStore });
  const original = reference.plan(executionRequest(reference, createResources));
  const trace = observed(reference);
  assert.equal((await runLive(original, reference.approve(original), { ...reference.ports(), provider: trace.provider }, () => null)).state, "verified");
  const persisted = referenceStore.writes;
  const latencies: number[] = [];
  const outcomes = { persistence: { verified: 0, held: 0 }, execution: { verified: 0, held: 0 } };
  let duplicates = 0;
  let duplicateSends = 0;
  let effects = 0;
  const check = (world: World, kind: "persistence" | "execution", plan: ChangePlan, report: Report, commands: readonly Command[]) => {
    const expected = new Map(stepsOf(plan).map((step, index) => [intentOf(plan.planDigest, index), step]));
    for (const command of commands) {
      assert.deepEqual(command.step, expected.get(command.intent), "the send is part of the approved step sequence");
      assert.deepEqual(command.change, plan.changes.find(({ ref }) => ref === command.step.change), "the send uses only the approved target and settings");
    }
    duplicateSends += commands.length - new Set(commands.map(({ intent }) => intent)).size;
    const values = [...world.cloud.effects.values()];
    duplicates += values.filter((count) => count > 1).length;
    effects += values.length;
    if (report.state === "verified") {
      assert.equal(world.journal.holder(SCOPE), null);
      outcomes[kind].verified++;
    } else {
      assert.equal(report.state, "failed");
      assert.ok(report.unresolved.length > 0);
      assert.equal(world.journal.holder(SCOPE), report.job);
      outcomes[kind].held++;
    }
  };
  for (const position of ["before", "after"] as const) {
    for (let nth = 1; nth <= persisted; nth++) {
      const store = new MemoryStore();
      const world = new World({ store: new FaultStore(store, nth, position) });
      const plan = world.plan(executionRequest(world, createResources));
      const approved = world.approve(plan);
      const live = observed(world);
      await assert.rejects(runLive(plan, approved, { ...world.ports(), provider: live.provider }, () => null), Crash);
      world.journal = new Journal(store);
      const start = performance.now();
      const resumed = observed(world);
      const result = await runLive(plan, approved, { ...world.ports(), provider: resumed.provider }, () => null);
      latencies.push(performance.now() - start);
      check(world, "persistence", plan, result, [...live.commands, ...resumed.commands]);
      const sent = world.cloud.commands;
      assert.equal(world.run(plan, approved).head, result.head);
      assert.equal(world.cloud.commands, sent);
    }
    for (let nth = 1; nth <= trace.boundaries.length; nth++) {
      const store = new MemoryStore();
      const world = new World({ store });
      const plan = world.plan(executionRequest(world, createResources));
      const approved = world.approve(plan);
      const live = observed(world, nth, position);
      await runLive(plan, approved, { ...world.ports(), provider: live.provider }, () => null);
      world.journal = new Journal(store);
      const start = performance.now();
      const resumed = observed(world);
      const result = await runLive(plan, approved, { ...world.ports(), provider: resumed.provider }, () => null);
      latencies.push(performance.now() - start);
      check(world, "execution", plan, result, [...live.commands, ...resumed.commands]);
      assert.equal(readJob(plan, world.ports())?.head, result.head);
    }
  }
  assert.equal(duplicates, 0);
  assert.equal(duplicateSends, 0);
  latencies.sort((a, b) => a - b);
  const percentile = (p: number) => Math.round(latencies[Math.ceil(latencies.length * p) - 1]! * 100) / 100;
  return {
    integration: "mock", resourcesCreated: createResources ? CREATES.length : 0, interpretation: comparePlans(), persistenceBoundaries: persisted, executionBoundaries: trace.boundaries,
    cases: latencies.length, outcomes, effects, duplicateIntents: duplicates, duplicateSends, recoveryMs: { p50: percentile(0.5), p95: percentile(0.95) },
  };
}

if (process.argv[1] !== undefined && import.meta.url === pathToFileURL(process.argv[1]).href) console.log(JSON.stringify(await rehearse(process.argv[2] === "--create-resources")));
