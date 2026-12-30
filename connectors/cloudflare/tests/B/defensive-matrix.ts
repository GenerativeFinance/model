/** Run session B's unmodified, synthetic regressions at one committed revision. */
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, realpathSync } from "node:fs";
import { isAbsolute, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { canonical, sha256 } from "../../policy/canonical.ts";
import { opened, replaceFile } from "./results.ts";

const root = fileURLToPath(new URL("../../", import.meta.url));
const git = (...args: string[]) => execFileSync("git", args, { cwd: root, encoding: "utf8" }).trim();

export function plannedSuites(paths: readonly string[]): string[] {
  return paths.flatMap((file) => {
    const suite = /^tests\/B\/([a-z][a-z0-9-]+)\.test\.ts$/.exec(file)?.[1];
    // The separate safeguards harness self-tests test mutations, not the unmodified authorization behavior.
    return suite && suite !== "safeguards" ? [suite] : [];
  }).sort();
}

export function tapCounts(stdout: string) {
  function countOf(label: string): number | undefined {
    const values = [...stdout.matchAll(new RegExp(`^# ${label} (\\d+)$`, "gm"))];
    const value = Number(values[0]?.[1]);
    return values.length === 1 && Number.isSafeInteger(value) ? value : undefined;
  }
  const tests = countOf("tests");
  const passed = countOf("pass");
  const failed = countOf("fail");
  const cancelled = countOf("cancelled");
  const skipped = countOf("skipped");
  const todo = countOf("todo");
  if (tests === undefined || passed === undefined || failed === undefined || cancelled === undefined ||
      skipped === undefined || todo === undefined || tests !== passed + failed + cancelled + skipped + todo) return null;
  return { tests, passed, failed, cancelled, skipped, todo };
}

function reusable(row: Record<string, unknown> | null): boolean {
  if (row === null) return false;
  return row.outcome === "passed" && Number.isSafeInteger(row.passed) && Number(row.passed) > 0 &&
    row.tests === row.passed && row.failed === 0 && row.cancelled === 0 && row.skipped === 0 && row.todo === 0 &&
    Array.isArray(row.failure_ids) && row.failure_ids.length === 0 &&
    Number.isSafeInteger(row.wall_ms) && Number(row.wall_ms) >= 0;
}

function main(): number {
  const [stateArg, limitArg, ...extra] = process.argv.slice(2);
  const suites = plannedSuites(git("ls-files", "-z", "--", "tests/B").split("\0"));
  const limit = limitArg === undefined ? suites.length : Number(limitArg);
  if (!stateArg || extra.length || !Number.isSafeInteger(limit) || limit < 1) throw new Error("usage: defensive-matrix.ts /private/state [suite-limit]");
  if (!isAbsolute(stateArg)) throw new Error("state must be an absolute path outside the checkout");
  mkdirSync(stateArg, { recursive: true, mode: 0o700 });
  const folder = realpathSync(stateArg);
  const checkout = git("rev-parse", "--show-toplevel");
  const path = relative(checkout, folder);
  if (path === "" || !(path === ".." || path.startsWith("../") || isAbsolute(path))) throw new Error("state must be outside the checkout");
  const commit = git("rev-parse", "HEAD");
  // The committed connector tree excludes caches emitted by Node and the Python peer during the run.
  const source = git("rev-parse", "HEAD:connectors/cloudflare");
  const checked = () => git("status", "--porcelain", "--untracked-files=all") === "" && git("rev-parse", "HEAD") === commit;
  if (!checked()) throw new Error("use a clean committed checkout");
  const testFile = (suite: string) => `tests/B/${suite}.test.ts`;
  const manifest = {
    version: 2, integration: "mock", commit, tree: git("rev-parse", "HEAD^{tree}"), source,
    lock: sha256(readFileSync(join(root, "package-lock.json"))), node: process.version, platform: process.platform, arch: process.arch, suites,
    pythonPeer: { commit, environment: ".venv" },
    tests: Object.fromEntries(suites.map((suite) => [suite, sha256(readFileSync(join(root, testFile(suite))))])),
  };
  const manifestPath = join(folder, "manifest.json");
  if (existsSync(manifestPath)) {
    if (canonical(opened(manifestPath)) !== canonical(manifest)) throw new Error("state belongs to another or damaged manifest");
  } else replaceFile(manifestPath, manifest);
  const rows: Record<string, unknown>[] = [];
  let ran = 0;
  let reused = 0;
  let savedMs = 0;
  for (const suite of suites) {
    const file = join(folder, `${suite}.json`);
    const previous = opened(file);
    if (existsSync(file) && (previous?.commit !== commit || previous.source !== source || previous.suite !== suite ||
        (previous.outcome === "passed" && !reusable(previous)))) {
      throw new Error(`invalid checkpoint for ${suite}`);
    }
    if (previous && reusable(previous)) {
      rows.push(previous);
      reused++;
      savedMs += Number(previous.wall_ms);
      continue;
    }
    if (ran === limit) break;
    ran++;
    const before = performance.now();
    const run = spawnSync(process.execPath, ["--test", testFile(suite)], {
      cwd: root, encoding: "utf8", timeout: 360_000, maxBuffer: 8 * 1024 * 1024,
      env: { PATH: process.env.PATH, TMPDIR: process.env.TMPDIR, GEFI_MODEL_TREES: checkout, PYTHONDONTWRITEBYTECODE: "1" },
    });
    if (!checked()) throw new Error("source changed while executing tests");
    const counts = tapCounts(run.stdout ?? "");
    const outcome = run.error ? (run.error as NodeJS.ErrnoException).code === "ETIMEDOUT" ? "timeout" : "unavailable"
      : run.signal ? "interrupted" : counts && counts.failed > 0 ? "failed"
      : run.status === 0 && counts && counts.tests > 0 && counts.tests === counts.passed ? "passed" : "unavailable";
    // TAP ordinals are diagnostic references. Free-form provider or test output never enters this report.
    const failure_ids = [...(run.stdout ?? "").matchAll(/^( *)not ok (\d+) - /gm)]
      .slice(0, 100).map((match) => `${match[1]!.length}:${match[2]}`);
    const row = { commit, source, suite, outcome, ...counts, failure_ids, wall_ms: Math.round(performance.now() - before) };
    replaceFile(file, row);
    rows.push(row);
  }
  const passed = rows.filter((row) => row.outcome === "passed").length;
  const complete = passed === suites.length;
  console.log(JSON.stringify({ ...manifest, complete, planned: suites.length, observed: rows.length, passed, ran, reused,
    saved_ms: savedMs, results: rows }, null, 2));
  return complete ? 0 : 1;
}

if (process.argv[1] === import.meta.filename) process.exitCode = main();
