/**
 * The program that takes safeguards out, from the outside: killed, damaged, at another revision and with tests that fail
 * anyway. It runs in a copy with one or two small source files and quick stand-ins for the tests. No outcome here is evidence.
 */
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { cpSync, existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test, type TestContext } from "node:test";
import { removals, ROOT } from "./removals.ts";
import { fingerprint, type Known, readRecord, readRuns, replaceFile, writeRecord } from "./results.ts";

const [CLOCK, LINES, REDACT, CURSOR] = ["policy/clock.ts", "audit/lines.ts", "audit/redact.ts", "policy/cursor.ts"] as const;
const text = (file: string): string => readFileSync(join(ROOT, file), "utf8");
const names = [...readFileSync(join(import.meta.dirname, "safeguards.ts"), "utf8").split("const STAGES")[1]!.split("];")[0]!.matchAll(/"([a-z-]+)"/g)].map((m) => m[1]!);
/** A test that fails, in one way or another, as soon as a file is not what it was. */
const notices = (title: string, file: string, then: string, options = "{}"): string =>
  `test(${JSON.stringify(title)}, ${options}, async () => { if (readFileSync(new URL("../../${file}", import.meta.url), "utf8") !== ${JSON.stringify(text(file))}) { ${then} } });\n`;
const HEAD = 'import { readFileSync } from "node:fs";\nimport { test } from "node:test";\n';

function checkout(t: TestContext, files: readonly string[], entries: readonly Known[] = []) {
  const temp = mkdtempSync(join(tmpdir(), "gefi-harness-"));
  t.after(() => rmSync(temp, { recursive: true, force: true }));
  const root = join(temp, "copy");
  for (const at of ["policy", "identity", "audit", "posture", "tests/B", "package.json", "package-lock.json"]) cpSync(join(ROOT, at), join(root, at), { recursive: true });
  symlinkSync(join(ROOT, "node_modules"), join(root, "node_modules"));
  const write = (at: string, what: string): void => writeFileSync(join(root, at), what);
  const list = text("tests/B/removals.ts").replace(/export const FILES = \[[\s\S]*?\];/, `export const FILES = ${JSON.stringify(files)};`);
  assert.ok(list.includes(JSON.stringify(files)));
  write("tests/B/removals.ts", list);
  for (const name of names) write(`tests/B/${name}.test.ts`, `${HEAD}test("quick", () => {});\n`);
  write("tests/B/limits.test.ts", HEAD + notices("the clock is whole", CLOCK, 'await new Promise((r) => setTimeout(r, 150)); throw new Error("changed: /srv/private/clock.ts token=synthetic-0123456789abcdef")'));
  write("tests/B/safeguards.json", JSON.stringify(entries));
  rmSync(join(root, "tests/B/safeguards.results.json"));
  const env = { ...process.env, TMPDIR: temp };
  const args = (more: readonly string[]): string[] => [join(root, "tests/B/safeguards.ts"), "--jobs", "1", ...more];
  const run = (...more: string[]) => {
    const { status, stdout, stderr } = spawnSync(process.execPath, args(more), { env, encoding: "utf8" });
    const last = stdout.trim().split("\n").at(-1)!;
    return { status, out: stdout + stderr, totals: (last.startsWith("{") ? JSON.parse(last) : {}) as Record<string, number> };
  };
  const folder = (state = join(root, ".gefi-model/safeguards")): string => join(state, fingerprint(root).slice(0, 16));
  const report = () => JSON.parse(readFileSync(join(root, "tests/B/safeguards.results.json"), "utf8")) as Record<string, unknown> & { failures: Record<string, string>; effort: { runs: unknown[] } };
  return { temp, root, env, args, run, write, folder, report };
}
const ids = (file: string): string[] => removals(file).map((r) => r.id);
/** The two safeguards in `audit/lines.ts`, which no stand-in notices, with an explanation in words. */
const EXPLAINED = removals(LINES).map((r): Known => ({ id: r.id, class: "equivalent", what: r.what, why: "made up for this test" }));

test("a run that was killed goes on, and comes to the same report as one that was not", async (t) => {
  const { temp, root, env, args, run, folder, report } = checkout(t, [CLOCK, LINES], EXPLAINED);
  const before = fingerprint(root);
  const planned = ids(CLOCK).length + ids(LINES).length;
  assert.match(run("--report").out, /REFUSED no_manifest/);

  const child = spawn(process.execPath, args([]), { env, stdio: "ignore" });
  const done = (): string[] => (existsSync(join(folder(), "checks")) ? readdirSync(join(folder(), "checks")).filter((n) => /^[0-9a-f]+\.json$/.test(n)) : []);
  const until = Date.now() + 60_000;
  while (done().length === 0 && Date.now() < until) await new Promise((r) => setTimeout(r, 10));
  child.kill("SIGKILL");
  await new Promise((r) => child.once("close", r));
  const kept = done();
  assert.ok(kept.length > 0 && kept.length < planned, `${kept.length} of ${planned}`);
  const first = readFileSync(join(folder(), "checks", kept[0]!), "utf8");
  assert.match(run("--report").out, /REFUSED missing_results/);
  assert.equal(existsSync(join(root, "tests/B/safeguards.results.json")), false);

  const resumed = run();
  assert.equal(resumed.status, 0, resumed.out);
  assert.match(resumed.out, new RegExp(`\\(retry\\): ${planned} checks, ${kept.length} of them done before`));
  assert.equal(readFileSync(join(folder(), "checks", kept[0]!), "utf8"), first, "what was done is not done again");
  const [killed, second] = readRuns(folder());
  assert.deepEqual([killed!.finished, second!.finished, second!.reused, second!.ran], [false, true, kept.length, planned - kept.length]);
  assert.ok(second!.saved_ms > 0 && second!.wall_ms > 0);
  if (process.platform === "linux") assert.ok(second!.peak_rss_kb! > 10_000);
  assert.equal(run("--report").status, 0);
  const one = report();

  assert.equal(run("--state", join(temp, "clean")).status, 0);
  assert.equal(run("--state", join(temp, "clean"), "--report").status, 0);
  const two = report();
  for (const part of ["complete", "source", "manifest", "totals", "outcomes", "modules", "follow_ups", "explained_in_words_only", "quiet", "failures"]) assert.deepEqual(one[part], two[part], part);
  assert.deepEqual([one.effort.runs.length, two.effort.runs.length], [2, 1]);
  assert.equal(one.failures[ids(CLOCK)[0]!], "limits.test.ts > the clock is whole: changed: <path> <redacted>");
  assert.equal(fingerprint(root), before, "the source was not touched");

  // A document or a commit is the same candidate. A test that changed is another one, and nothing is taken over.
  writeFileSync(join(root, "tests/B/ledger.test.ts"), `${HEAD}test("another", () => {});\n`);
  assert.match(run("--report").out, /REFUSED no_manifest/);
  assert.match(run("--id", ids(CLOCK)[0]!).out, /\(new, results of 1 other candidates are not used\): 1 checks, 0 of them done before/);
});

test("without a baseline that passes, nothing is tried and nothing is recorded", (t) => {
  const { run, write, folder } = checkout(t, [CLOCK]);
  write("tests/B/tools.test.ts", `${HEAD}test("always wrong", () => { throw new Error("no"); });\n`);
  const { status, out, totals } = run();
  assert.equal(status, 2);
  assert.match(out, /REFUSED baseline_noticed: .*tools\.test\.ts > always wrong: no\. Nothing was tried/);
  assert.deepEqual([totals, existsSync(join(folder(), "checks"))], [{}, false]);
  assert.deepEqual(readRuns(folder()).map((r) => [r.finished, r.ran]), [[false, 0]]);
});

test("a dead worker and a test without an end are told apart, are no answer, and are tried again", (t) => {
  const { run, write, folder, report } = checkout(t, [REDACT, CURSOR]);
  write("tests/B/adversarial.test.ts", HEAD + notices("dies", REDACT, 'process.kill(process.pid, "SIGKILL"); await new Promise((r) => setTimeout(r, 1000));'));
  write("tests/B/inventory.test.ts", HEAD + notices("waits", CURSOR, "await new Promise((r) => setTimeout(r, 400));", "{ timeout: 100 }"));
  const { status, out, totals } = run();
  const [died, hung] = [ids(REDACT), ids(CURSOR)];
  assert.equal(status, 1, out);
  assert.deepEqual([totals.crashed, totals.hung, totals.unavailable, totals.executed], [died.length, hung.length, died.length + hung.length, 0]);
  const one = readRecord(folder(), died[0]!)!;
  assert.deepEqual([one.outcome, one.by, one.tests, one.reason], ["crashed", null, ["adversarial.test.ts"], "ended by SIGKILL"]);
  assert.deepEqual(readRecord(folder(), hung[0]!)!.tests, ["inventory.test.ts > waits"]);
  assert.equal(run("--report").status, 1);
  assert.equal(report().complete, false);
  assert.match(run("--id", died[0]!).out, /1 checks, 0 of them done before/);
});

test("damaged, mixed, conflicting and incomplete results and old explanations are refused", (t) => {
  const [first, second] = ids(LINES) as [string, string];
  const [one, two] = EXPLAINED as [Known, Known];
  const entries: Known[] = [{ ...one, class: "redundant", behind: [second] }, two];
  const { run, write, folder } = checkout(t, [CLOCK, LINES], entries);
  // The stand-in notices only when both are gone.
  const both = text(LINES);
  const parts = removals(LINES).map((r) => both.slice(Math.max(0, r.from - 12), r.from) + r.put + both.slice(r.to, r.to + 12));
  write("tests/B/archive.test.ts", `${HEAD}test("one is enough", () => { const now = readFileSync(new URL("../../${LINES}", import.meta.url), "utf8"); if (${JSON.stringify(parts)}.every((p) => now.includes(p))) throw new Error("both are gone"); });\n`);
  const shards = [run("--shard", "1/2"), run("--shard", "2/2")];
  assert.deepEqual(shards.map((s) => s.status), [0, 0], shards.map((s) => s.out).join("\n"));
  assert.equal(shards[0]!.totals.planned! + shards[1]!.totals.planned!, ids(CLOCK).length + 3);
  assert.equal(run("--pairs").totals.planned, 3, "a pair comes with its parts");
  assert.equal(run("--report").status, 0);

  const at = (key: string): string => join(folder(), "checks", `${key}.json`);
  const pair = `${first}+${second}`;
  const good = readRecord(folder(), pair)!;
  const refused = (code: string): void => { const { status, out } = run("--report"); assert.equal(status, 2, out); assert.match(out, new RegExp(`REFUSED ${code}:`)); }; // prettier-ignore

  writeFileSync(at(pair), readFileSync(at(pair), "utf8").slice(0, 40));
  refused("damaged_results");
  const again = run("--pairs");
  assert.match(again.out, new RegExp(`DAMAGED: the result of ${pair.replace("+", "\\+")} `));
  assert.match(again.out, /3 checks, 2 of them done before/);

  replaceFile(at(pair), { ...good, outcome: "hung", by: null });
  refused("incomplete_pairs");
  replaceFile(at(pair), { ...good, candidate: "0".repeat(64) });
  refused("mixed_candidates");
  assert.match(run().out, /REFUSED mixed_candidates/);
  replaceFile(at(pair), { ...good });
  writeRecord(folder(), { ...good, outcome: "quiet", by: null });
  refused("conflicting_results");
  rmSync(join(folder(), "checks", `${pair}.quiet.json`));
  assert.equal(run("--report").status, 0);

  write("tests/B/safeguards.json", JSON.stringify([...entries, { id: ids(CLOCK)[0], class: "equivalent", what: "", why: "old" }]));
  refused("stale_explanations");
  write("tests/B/safeguards.json", JSON.stringify([...entries, { ...two, id: "0".repeat(12) }]));
  refused("stale_explanations");
  write("tests/B/safeguards.json", JSON.stringify([one, two]));
  refused("other_manifest");
  write("tests/B/safeguards.json", JSON.stringify(entries));
  rmSync(at("none"));
  refused("no_baseline");
  for (const wrong of [["--shard", "3/2"], ["--jobs", "0"], ["--id", "nothing"], ["--shard", "1"]]) assert.match(run(...wrong).out, /REFUSED (?:bad_option|nothing_chosen)/, wrong.join(" "));
});
