/** `node tests/C/bench-compaction.ts 10000` replaces an archive of four versions after one account and one Worker were revoked. integration: mock */
import { mkdirSync, mkdtempSync, readdirSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { HistoryArchive } from "../../inventory/archive.ts";
import { planCompaction, stageCompaction, type Authority } from "../../inventory/compaction.ts";
import { runIncrement } from "../../inventory/increment.ts";
import { adaptersWith, allowAll, EPOCH, fixedClock, scan } from "./cloud.ts";
import { buildWorld } from "./world.ts";

const HOUR = 3_600_000;
const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
const mib = (bytes: number): number => Math.round((bytes / 1_048_576) * 10) / 10;
function timed<T>(work: () => T): readonly [T, number] {
  const start = performance.now();
  const result = work();
  return [result, Math.round(performance.now() - start)];
}

for (const wanted of process.argv.slice(2).map(Number)) {
  const n = (count: number): number => Math.max(1, Math.round((count * wanted) / 50_000));
  const world = buildWorld({ workers: n(600), stores: n(500), records: n(1000), routes: n(300), pages: n(100) });
  const dir = mkdtempSync(join(tmpdir(), "bench-compaction-"));
  const directory = join(dir, "staging");
  mkdirSync(directory, { mode: 0o700 });
  try {
    let head = (await scan(world)).snapshot;
    const [first, last] = [world.scope.accounts[0]!, world.scope.accounts.at(-1)!];
    const floor = [{ subject: { account: last.alias }, at: at(4) }, { subject: { ref: head.nodes.find((node) => node.kind === "worker" && node.account === first.alias)!.ref }, at: at(4) }];
    const path = join(dir, "history.sqlite");
    const archive = new HistoryArchive(path, { maxAgeMs: 24 * HOUR, floor });
    archive.append(head);
    for (let step = 1; step <= 3; step += 1) {
      world.cloud.rows("d1.list", first.id)[step]!["jurisdiction"] = "eu";
      head = (await runIncrement({ scope: world.scope, provider: world.cloud, policy: allowAll, clock: fixedClock(EPOCH + step * HOUR), integration: "mock", base: head, accounts: [first.alias] }, adaptersWith())).snapshot;
      archive.append(head);
    }
    const rules: Authority = { scopeRevision: "scope-1", retention: { revision: "policy-1", holds: [] }, floor, checkpoints: [] };
    const [plan, plan_ms] = timed(() => planCompaction(archive, rules, at(5)));
    let [calls, peak, written] = [0, 0, 0];
    const start = performance.now();
    const [staged, stage_ms] = timed(() => stageCompaction(archive, plan, {
      directory, basis: "bench", authority: () => {
        // The second call comes when the file is written and before it is compared.
        if ((calls += 1) === 2) written = performance.now() - start;
        peak = Math.max(peak, statSync(path).size + readdirSync(directory).reduce((sum, name) => sum + statSync(join(directory, name)).size, 0));
        return rules;
      },
    }));
    const { receipt } = staged;
    archive.close();
    const [, open_ms] = timed(() => new HistoryArchive(staged.path, { maxAgeMs: 24 * HOUR, expectedHead: receipt.head, floor }).close());
    console.log(JSON.stringify({
      integration: "mock", node: process.version, resources: head.nodes.length, accounts: world.scope.accounts.length, parts: Object.fromEntries(Object.entries(plan.parts).map(([name, part]) => [name, part.count])), erased: plan.resources, compared: receipt.compared,
      mib_before: mib(receipt.bytes.before), mib_retained: mib(receipt.bytes.after), mib_peak: mib(peak), plan_ms, stage_ms, of_that_write_ms: Math.round(written), of_that_verify_ms: Math.round(stage_ms - written), open_candidate_ms: open_ms, rss_mib: Math.round(process.memoryUsage().rss / 1_048_576),
    }));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
