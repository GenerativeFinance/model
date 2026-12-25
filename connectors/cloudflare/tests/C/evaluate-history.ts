/** A large estate that changes between incremental scans. A ledger written beside the changes says what each time must answer. */
import { compareSnapshots } from "../../inventory/drift.ts";
import { History, MemoryStore } from "../../inventory/history.ts";
import { refFor } from "../../inventory/identity.ts";
import { runIncrement } from "../../inventory/increment.ts";
import { ProvenanceRegister, storageFrom } from "../../inventory/provenance.ts";
import { graphProblems } from "../../inventory/snapshot.ts";
import type { Ref, ResourceKind } from "../../inventory/types.ts";
import { sha256 } from "../../inventory/canonical.ts";
import { adaptersWith, allowAll, EPOCH, fail, fixedClock, scan, seeded } from "./cloud.ts";
import { difference, keysOf, spread, timed, type Report } from "./evaluate.ts";
import { buildWorld, worldId, type Size } from "./world.ts";

const HOUR = 3_600_000;
const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
/** One database in the ledger: its name, its jurisdiction, and the Worker bound to it. `null` stands for a failed read. */
type Truth = Map<string, { readonly ref: Ref; readonly jurisdiction: string | null } | null>;

export async function evaluateHistory(setup: { readonly size: Size; readonly increments: number; readonly queries: number }): Promise<Report> {
  const world = buildWorld(setup.size);
  const { scope, cloud } = world;
  const random = seeded(21);
  const pick = <T>(items: readonly T[]): T => items[Math.floor(random() * items.length)] as T;
  const report: Record<string, Report[string]> = {};
  const started = heap();
  const scanTime: number[] = [];
  const first = (await timed(scanTime, () => scan(world))).snapshot;
  const { missing, surplus } = difference(world.ledger, keysOf(first));
  Object.assign(report, { resources: first.nodes.length, edges: first.edges.length, missing, surplus, graph_problems: graphProblems(first).length, full_scan_ms: Math.round(scanTime[0]!) });

  // Accounts with their own data. The shared one is read by id and would need its grant changed for a new resource.
  const accounts = scope.accounts.filter((item) => item.isolation === "dedicated");
  const refOf = (alias: string, env: string, kind: ResourceKind, id: string): Ref => refFor({ project: scope.project, env, account: alias, zone: null, kind, identity: "provider", id });
  const truths: Truth[] = [];
  const record = (alias: string | null, failed: boolean): void => {
    const truth: Truth = new Map(truths.at(-1));
    for (const { alias: name, id, env } of accounts) {
      if (alias !== null && name !== alias) continue;
      const rows = new Map(cloud.rows("d1.list", id).map((row) => [String(row["name"]), row]));
      const known = [...truth.keys()].filter((key) => key.startsWith(`${name}|`));
      if (failed) for (const key of known) { if (truth.get(key) !== undefined) truth.set(key, null); }
      else {
        for (const key of known) if (!rows.has(key.split("|")[1]!)) truth.delete(key);
        for (const [label, row] of rows) truth.set(`${name}|${label}`, { ref: refOf(name, env, "d1_database", String(row["uuid"])), jurisdiction: (row["jurisdiction"] as string | undefined) ?? null });
      }
    }
    truths.push(truth);
  };
  record(null, false);

  const clock = fixedClock();
  const history = new History({ store: new MemoryStore(), maxAgeMs: 1000 * HOUR });
  const appendTime: number[] = [];
  await timed(appendTime, () => history.append(first));
  let head = first;
  let driftErrors = 0;
  let falseRemovals = 0;
  let callsOutside = 0;
  const incrementTime: number[] = [];
  const compareTime: number[] = [];
  const allRefs = new Map<string, Ref>([...truths[0]!].map(([key, value]) => [key, value!.ref]));
  for (let step = 1; step <= setup.increments; step += 1) {
    const grant = accounts[step % accounts.length]!;
    const failed = step % 4 === 0;
    const rows = cloud.rows("d1.list", grant.id);
    const before = truths.at(-1)!;
    // Twenty new, ten gone, ten changed. Gone ones are taken from the tail, which no Worker binds.
    const added = Array.from({ length: 20 }, (_, index) => ({ uuid: worldId(`new-${step}-${index}`), name: `new-${step}-${index}` }));
    if (!failed) {
      rows.splice(rows.length - 10, 10);
      rows.push(...added);
      for (let index = 0; index < 10; index += 1) rows[index]!["jurisdiction"] = step <= accounts.length ? "eu" : "fedramp";
    }
    cloud.fault = failed ? (call) => (call.operation === "d1.list" ? fail("timeout") : undefined) : () => undefined;
    cloud.calls.length = 0;
    const { snapshot } = await timed(incrementTime, () => runIncrement({ scope, provider: cloud, policy: allowAll, clock: fixedClock(EPOCH + step * HOUR), integration: "mock", base: head, accounts: [grant.alias] }, adaptersWith()));
    callsOutside += cloud.calls.filter((call) => { const id = call.path["account_id"]; return id !== undefined && id !== grant.id; }).length;
    const drift = await timed(compareTime, () => compareSnapshots(head, snapshot));
    if (failed) falseRemovals += drift.removed.length;
    else {
      const back = [...before].some(([key, value]) => key.startsWith(`${grant.alias}|`) && value === null);
      // After a failed read the scan cannot tell new from newly visible, so nothing may be called `added`.
      if (back ? drift.added.length !== 0 : drift.added.filter((node) => node.kind === "d1_database").length !== 20 || drift.changed.filter((node) => node.kind === "d1_database").length !== 10 || drift.removed.filter((node) => node.kind === "d1_database").length !== 10) driftErrors += 1;
    }
    record(grant.alias, failed);
    for (const [key, value] of truths.at(-1)!) if (value !== null) allRefs.set(key, value.ref);
    await timed(appendTime, () => history.append(snapshot));
    head = snapshot;
  }
  clock.at = EPOCH + setup.increments * HOUR;
  Object.assign(report, {
    versions: history.versions.length, resources_at_end: head.nodes.length, calls_outside_increment: callsOutside, drift_errors: driftErrors, false_removals: falseRemovals,
    increment_ms: spread(incrementTime), append_ms: spread(appendTime), compare_ms: spread(compareTime), heap_mib: Math.round((heap() - started) / 1_048_576),
  });

  // Point in time: every answer is compared with the ledger of that version.
  const [stateTime, coldTime, searchTime, walkTime]: [number[], number[], number[], number[]] = [[], [], [], []];
  let [stateErrors, searchErrors, walkErrors] = [0, 0, 0];
  const keys = [...allRefs.keys()];
  const everyVersion = truths.map((_, version) => version);
  // One warm-up per version, reported apart. At most four graphs stay loaded, so queries go version by version.
  for (const version of everyVersion) {
    await timed(coldTime, () => history.searchAt("svc-0001", at(version)));
    const truth = truths[version]!;
    for (let round = 0; round < Math.ceil(setup.queries / truths.length); round += 1) {
      const key = pick(keys);
      const time = at(version + random() * 0.99);
      const state = await timed(stateTime, () => history.stateAt(allRefs.get(key)!, time));
      const expected = truth.get(key);
      const seenBefore = truths.slice(0, version + 1).some((item) => item.has(key));
      const right = expected === undefined ? state.status === (seenBefore ? "absent" : "not_recorded")
        : expected === null ? state.status === "unknown" : state.status === "present" && (state.node.attrs["jurisdiction"] ?? null) === expected.jurisdiction;
      if (!right) stateErrors += 1;

      const prefix = pick(["new-1", "svc-00", "svc-001", "app-0001", "zzz"]);
      const answer = await timed(searchTime, () => history.searchAt(prefix, time, { kinds: ["d1_database"], limit: 100_000 }));
      const wanted = [...truth].filter(([name, value]) => value !== null && name.split("|")[1]!.startsWith(prefix)).map(([, value]) => value!.ref);
      if (round % 20 === 0) {
        const own = new Set(accounts.map((item) => item.alias));
        const { missing: lost, surplus: extra } = difference(wanted, answer.matches.filter((item) => own.has(item.account)).map((item) => item.ref));
        searchErrors += lost + extra;
      }
      const grant = pick(accounts);
      const worker = `app-${String(Math.floor(random() * setup.size.workers)).padStart(4, "0")}`;
      const ref = refOf(grant.alias, grant.env, "worker", worker);
      const found = await timed(walkTime, () => history.dependenciesAt(ref, time, "out", { maxDepth: 2 }));
      const databases = found?.resources.filter((item) => item.resource.kind === "d1_database").map((item) => item.resource.label) ?? [];
      const bound = (world.databasesOf.get(`${grant.alias}|${worker}`) ?? []).filter((name) => truth.get(`${grant.alias}|${name}`));
      if (found === null || databases.join() !== bound.join() || (bound.length === 0 && found.complete)) walkErrors += 1;
    }
  }
  Object.assign(report, {
    queries: everyVersion.length * Math.ceil(setup.queries / truths.length), state_errors: stateErrors, search_errors: searchErrors, walk_errors: walkErrors,
    open_version_ms: spread(coldTime), state_ms: spread(stateTime), search_ms: spread(searchTime), walk_ms: spread(walkTime),
  });

  // Provenance: every present database holds one dataset. Every seventh lacks a right, every eleventh is another project's.
  const second = (value: string): string => `${value.slice(0, 19)}Z`;
  const register = new ProvenanceRegister({ clock, storage: storageFrom(history, clock) });
  const placed = [...truths.at(-1)!].filter((item): item is [string, { ref: Ref; jurisdiction: string | null }] => item[1] !== null);
  const [then, later] = [second(at(0)), second(at(9999))];
  for (const [index, [, { ref }]] of placed.entries()) {
    const id = { datasetId: `synthetic-${index}`, revision: "r1" };
    register.add({ ...id, contentDigest: sha256(String(index)), vintage: then, retrievedAt: then, recordedAt: then, recordedBy: "fixture-producer", jurisdictions: "any", retainUntil: later, transformations: [], projects: [index % 11 === 0 ? "demo-other" : scope.project], storedIn: [ref] });
    if (index % 7 !== 0) register.decide({ ...id, right: "storage", decision: "granted", basis: "contract", basisDigest: sha256("synthetic"), decidedBy: "fixture-officer", decidedAt: then, expiresAt: later });
  }
  const judgeTime: number[] = [];
  let [judgeErrors, leaks] = [0, 0];
  for (const [index] of placed.entries()) {
    const answer = await timed(judgeTime, () => register.judge({ datasetId: `synthetic-${index}`, use: "storage", project: scope.project, specialist: null, jurisdiction: "eu" }));
    const expected = index % 11 === 0 ? "dataset_unknown" : index % 7 === 0 ? "right_absent" : undefined;
    if (answer.refusals[0]?.code !== expected) judgeErrors += 1;
    if (index % 11 === 0 && answer.revision !== null) leaks += 1;
  }
  // Another project's refs and a revoked account must give nothing at any time.
  const foreign = (key: string): Ref => { const [alias, label] = key.split("|") as [string, string]; return refFor({ project: "demo-other", env: "prod", account: alias, zone: null, kind: "d1_database", identity: "provider", id: worldId(`d1-${alias}-${label}`) }); };
  for (const key of keys) if (history.stateAt(foreign(key), at(setup.increments)).status !== "not_recorded") leaks += 1;
  const hidden = accounts[0]!.alias;
  history.revoke({ account: hidden }, at(setup.increments));
  for (const version of [0, setup.increments]) leaks += history.searchAt("", at(version), { limit: 1_000_000 }).matches.filter((item) => item.account === hidden).length;
  for (const [key, ref] of allRefs) if (key.startsWith(`${hidden}|`) && (history.stateAt(ref, at(0)).status !== "not_recorded" || history.eventsOf(ref, at(setup.increments)).length > 0)) leaks += 1;
  const text = JSON.stringify(head);
  leaks += world.foreign.filter((name) => text.includes(name)).length + scope.accounts.filter(({ id }) => text.includes(id)).length;
  Object.assign(report, { datasets: placed.length, judge_errors: judgeErrors, judge_ms: spread(judgeTime), leaks });
  return report;
}

function heap(): number {
  globalThis.gc?.();
  return process.memoryUsage().heapUsed;
}
