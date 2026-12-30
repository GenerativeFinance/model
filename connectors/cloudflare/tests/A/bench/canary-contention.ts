/** Run the unchanged cap and crash assertions while a separate file is written and synced on the same filesystem. */
import { execFile } from "node:child_process";
import { mkdtemp, open, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const count = Number(process.argv[2] ?? "3");
if (!Number.isInteger(count) || count < 1 || count > 10) throw new Error("provide 1 to 10 rounds");
const tests = fileURLToPath(new URL("../", import.meta.url));
const root = await mkdtemp(join(tmpdir(), "canary-contention-"));
const disk = await open(join(root, "independent-writes"), "wx", 0o600);
const block = Buffer.alloc(64 * 1024, 17);
const rounds: { elapsedMs: number; syncedBlocks: number; tests: number }[] = [];
try {
  for (let n = 0; n < count; n += 1) {
    let writing = true;
    let syncedBlocks = 0;
    async function pressure(): Promise<void> {
      while (writing) {
        const { bytesWritten } = await disk.write(block, 0, block.length, 0);
        if (bytesWritten !== block.length) throw new Error("incomplete contention write");
        await disk.sync();
        syncedBlocks += 1;
        await sleep(5);
      }
    }
    const start = performance.now();
    const run = promisify(execFile)(process.execPath, ["--test", join(tests, "canary.test.ts"), join(tests, "canary-faults.test.ts")], {
      env: { ...process.env, TMPDIR: root, TMP: root, TEMP: root }, timeout: 120_000,
    }).finally(() => { writing = false; });
    const [result] = await Promise.allSettled([run, pressure()]).then((outcomes) => {
      for (const outcome of outcomes) if (outcome.status === "rejected") throw outcome.reason;
      return outcomes;
    });
    if (result?.status !== "fulfilled") throw new Error("no test result");
    const resultText = result.value.stdout;
    const testsPassed = /^# pass (\d+)$/m.exec(resultText);
    if (!testsPassed || !/^# fail 0$/m.test(resultText) || syncedBlocks < 1) throw new Error("incomplete contention run");
    rounds.push({ elapsedMs: Math.round(performance.now() - start), syncedBlocks, tests: Number(testsPassed[1]) });
  }
  console.log(JSON.stringify({ integration: "mock", node: process.version, blockBytes: block.length, rounds }, null, 2));
} finally {
  await disk.close();
  await rm(root, { force: true, recursive: true });
}
