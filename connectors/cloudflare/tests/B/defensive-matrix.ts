/** Run unmodified, synthetic defensive suites at one committed revision. */
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, realpathSync } from "node:fs";
import { isAbsolute, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { canonical } from "../../policy/canonical.ts";
import { fingerprint, opened, replaceFile } from "./results.ts";

const root = fileURLToPath(new URL("../../", import.meta.url));
const git = (...args: string[]) => execFileSync("git", args, { cwd: root, encoding: "utf8" }).trim();
const suites = ["credentials", "gate", "connector", "release", "assurance", "chains", "inventory", "parity", "posture"];

function main(): number {
  const [stateArg, limitArg, ...extra] = process.argv.slice(2);
  const limit = limitArg === undefined ? suites.length : Number(limitArg);
  if (!stateArg || extra.length || !Number.isSafeInteger(limit) || limit < 1) throw new Error("usage: defensive-matrix.ts /private/state [suite-limit]");
  if (!isAbsolute(stateArg)) throw new Error("state must be an absolute path outside the checkout");
  mkdirSync(stateArg, { recursive: true, mode: 0o700 });
  const folder = realpathSync(stateArg);
  const path = relative(git("rev-parse", "--show-toplevel"), folder);
  if (path === "" || !(path === ".." || path.startsWith("../") || isAbsolute(path))) throw new Error("state must be outside the checkout");
  const commit = git("rev-parse", "HEAD");
  const source = fingerprint(root);
  const checked = () => git("status", "--porcelain", "--untracked-files=all") === "" && git("rev-parse", "HEAD") === commit && fingerprint(root) === source;
  if (!checked()) throw new Error("use a clean committed checkout");
  const manifest = { integration: "mock", commit, source, node: process.version, platform: process.platform, suites };
  const manifestPath = join(folder, "manifest.json");
  if (existsSync(manifestPath)) {
    if (canonical(opened(manifestPath)) !== canonical(manifest)) throw new Error("state belongs to another or damaged manifest");
  } else replaceFile(manifestPath, manifest);
  const rows = [];
  let ran = 0;
  let reused = 0;
  for (const suite of suites) {
    const file = join(folder, `${suite}.json`);
    const previous = opened(file);
    if (existsSync(file) && (previous?.commit !== commit || previous.source !== source || previous.suite !== suite)) {
      throw new Error(`invalid checkpoint for ${suite}`);
    }
    if (previous?.outcome === "passed" && Number.isSafeInteger(previous.passed) && Number(previous.passed) > 0) {
      rows.push(previous);
      reused++;
      continue;
    }
    if (ran === limit) break;
    ran++;
    const before = performance.now();
    const run = spawnSync(process.execPath, ["--test", `tests/B/${suite}.test.ts`], {
      cwd: root, encoding: "utf8", timeout: 180_000, maxBuffer: 8 * 1024 * 1024,
      env: { PATH: process.env.PATH, TMPDIR: process.env.TMPDIR },
    });
    if (!checked()) throw new Error("source changed while executing tests");
    const count = (name: string) => Number(new RegExp(`^# ${name} (\\d+)$`, "m").exec(run.stdout ?? "")?.[1] ?? 0);
    const [passed, failed, skipped] = [count("pass"), count("fail"), count("skipped")];
    const outcome = run.error ? (run.error as NodeJS.ErrnoException).code === "ETIMEDOUT" ? "timeout" : "unavailable"
      : run.signal ? "interrupted" : failed > 0 ? "failed" : run.status === 0 && passed > 0 && skipped === 0 ? "passed" : "unavailable";
    const row = { commit, source, suite, outcome, passed, failed, skipped, wall_ms: Math.round(performance.now() - before) };
    replaceFile(file, row);
    rows.push(row);
  }
  const complete = rows.length === suites.length && rows.every((r) => r.outcome === "passed");
  console.log(JSON.stringify({ ...manifest, complete, ran, reused, results: rows }, null, 2));
  return complete ? 0 : 1;
}

process.exitCode = main();
