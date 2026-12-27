/** `node --expose-gc tests/C/bench-archive.ts 10000 50000 100000` measures the stored history. One JSON report per size. integration: mock */
import { mkdtempSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { HistoryArchive } from "../../inventory/archive.ts";
import { evidenceRecord } from "../../inventory/evidence.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { affectedBy } from "../../inventory/impact.ts";
import { runIncrement } from "../../inventory/increment.ts";
import { coverageReport } from "../../inventory/report.ts";
import { adaptersWith, allowAll, EPOCH, fixedClock, scan, seeded } from "./cloud.ts";
import { difference, keysOf, spread } from "./evaluate.ts";
import { buildWorld } from "./world.ts";

const HOUR = 3_600_000;
const OPTIONS = { maxAgeMs: 24 * HOUR };
const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
const round = (value: number): number => Math.round(value * 10) / 10;
async function timed<T>(work: () => T | Promise<T>): Promise<readonly [T, number]> {
  const start = performance.now();
  const result = await work();
  return [result, round(performance.now() - start)];
}

for (const wanted of process.argv.slice(2).map(Number)) {
  const scale = wanted / 50_000;
  const n = (count: number): number => Math.max(1, Math.round(count * scale));
  const world = buildWorld({ workers: n(600), stores: n(500), records: n(1000), routes: n(300), pages: n(100) });
  const dir = mkdtempSync(join(tmpdir(), "bench-archive-"));
  const path = join(dir, "history.sqlite");
  try {
    const [{ snapshot }, scan_ms] = await timed(() => scan(world));
    const { missing, surplus } = difference(world.ledger, keysOf(snapshot));
    const archive = new HistoryArchive(path, OPTIONS);
    const [, first_append_ms] = await timed(() => archive.append(snapshot));
    const first_mib = round(statSync(path).size / 1_048_576);
    const grant = world.scope.accounts[0]!;
    let head = snapshot;
    const increments: number[] = [];
    const appends: number[] = [];
    for (let step = 1; step <= 3; step += 1) {
      world.cloud.rows("d1.list", grant.id)[step]!["jurisdiction"] = "eu";
      const [next, took] = await timed(() => runIncrement({ scope: world.scope, provider: world.cloud, policy: allowAll, clock: fixedClock(EPOCH + step * HOUR), integration: "mock", base: head, accounts: [grant.alias] }, adaptersWith()));
      head = next.snapshot;
      increments.push(took);
      appends.push((await timed(() => archive.append(head)))[1]);
    }
    const databases = head.nodes.filter((node) => node.kind === "d1_database" && node.account === grant.alias);
    archive.close();
    const [again, reopen_ms] = await timed(() => new HistoryArchive(path, { ...OPTIONS, expectedHead: archive.head }));
    const random = seeded(5);
    const pick = (): string => databases[Math.floor(random() * databases.length)]!.ref;
    const [, first_query_ms] = await timed(() => again.history.stateAt(pick(), at(3)));
    const states: number[] = [];
    for (let index = 0; index < 1000; index += 1) states.push((await timed(() => again.history.stateAt(pick(), at(3))))[1]);
    const graph = new ResourceGraph(head);
    const impacts: number[] = [];
    let affected = 0;
    for (let index = 0; index < 200; index += 1) {
      const start = performance.now();
      affected += affectedBy(graph, { ref: pick(), action: "delete" }).items.length;
      impacts.push(performance.now() - start);
    }
    const [, report_ms] = await timed(() => coverageReport(head));
    const workers = head.nodes.filter((node) => node.kind === "worker");
    const pictures: number[] = [];
    const records: number[] = [];
    for (let index = 0; index < 100; index += 1) {
      const { ref } = workers[Math.floor(random() * workers.length)]!;
      const start = performance.now();
      again.history.pictureAt(ref, at(3));
      const middle = performance.now();
      evidenceRecord(again.history, { handle: `ref_${"1".repeat(40)}`, kind: "worker", env: "prod", ref }, at(3));
      pictures.push(middle - start);
      records.push(performance.now() - middle);
    }
    // One Worker and everything in it, from every version.
    const subject = { ref: workers[0]!.ref };
    again.revoke(subject, at(3));
    const [erased, erase_ms] = await timed(() => again.eraseInto(join(dir, "erased.sqlite"), subject, { at: at(3), basis: "bench" }));
    const changed = again.history.driftBetween(at(0), at(3))!.changed.length;
    again.close();
    console.log(JSON.stringify({
      integration: "mock", node: process.version, resources: head.nodes.length, edges: head.edges.length, missing, surplus, changed_found: changed, scan_ms, first_append_ms, increment_ms: spread(increments),
      append_ms: spread(appends), file_mib_first: first_mib, file_mib_after_4: round(statSync(path).size / 1_048_576), reopen_4_versions_ms: reopen_ms, first_query_ms, state_ms: spread(states), impact_ms: spread(impacts), impact_findings: affected, report_ms,
      picture_ms: spread(pictures), evidence_record_ms: spread(records), erase_ms, erased: erased.receipt.resources,
      rss_mib: Math.round(process.memoryUsage().rss / 1_048_576),
    }));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
