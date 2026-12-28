/**
 * Takes one safeguard at a time out of a copy of this session's code and expects the tests to notice.
 *
 *   node tests/B/safeguards.ts [--jobs 4] [--minutes 30] [--shard 1/4] [--only policy/ledger.ts] [--id X] [--pairs] [--state FOLDER] [--list] [--report]
 *
 * It can be stopped at any time: call it again and it goes on. Use shards for several processes. Results are kept in
 * `.gefi-model/safeguards/`, one folder for each state of the source (`results.ts`), and nothing that Git tracks is
 * written. `--report` runs nothing and writes `safeguards.results.json`, which is refused while anything has no result
 * or does not belong together. How to read and repeat it: `notes/B/safeguards.md`.
 *
 * Exit code 0: every removal was noticed or is explained. 1: something is open, or has no answer yet. 2: refused.
 *
 * What the tests do not notice has to be explained in `safeguards.json`, with one of these classes:
 *
 * - `equivalent`: taking it out changes nothing that anyone could see.
 * - `redundant`: another control refuses the same thing. `behind` names it when it is on the list too. Then both are
 *   taken out together, and the tests have to notice that.
 * - `unproven`: no test shows it, and the reason says why. It is a gap.
 */
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { availableParallelism, constants, tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { parseArgs } from "node:util";
import { FILES, type Removal, removals, ROOT } from "./removals.ts";
import { addResult, BASELINE, type Check, CLASSES, dropDamaged, fingerprint, freezeManifest, isAnswer, type Known, type Manifest, manifestDigest, manifestOf, outcomeDigest, readManifest, readRecord, readRecords, readResults, readRuns, reduce, Refused, type Run, type Summary, writeRecord, writeRun } from "./results.ts";
import { killAll, peakOfAll, type Ran, runTests } from "./tap.ts";

/** From quick to slow. The first one that fails ends the search. */
const STAGES = [
  ["compat", "limits", "profile", "ledger", "reserve", "refusals", "ambiguous", "lifecycle"], ["chains", "writers", "inventory", "gate", "isolation", "assurance", "credentials", "archive", "durable", "agreement"], ["review", "posture", "parity", "connector"], ["release", "recovery", "step-recovery", "tools"],
  ["attacks-steps", "attacks-approval", "catalogue"], ["attacks-release", "attacks-tools", "adversarial", "concurrency", "property"],
]; // prettier-ignore
/** The tests that are about a file are asked before all others. As with a hint, a bad guess costs time and changes no outcome. */
const ABOUT: Record<string, readonly string[]> = {
  "audit/archive.ts": ["archive"], "audit/lines.ts": ["archive"], "audit/migrate.ts": ["compat", "archive"], "audit/checkpoint.ts": ["chains"], "audit/journal.ts": ["chains"], "audit/register.ts": ["durable", "lifecycle"], "audit/recovery.ts": ["recovery", "chains"], "audit/receipt.ts": ["limits", "chains"], "audit/review.ts": ["agreement", "recovery"], "audit/redact.ts": ["adversarial"],
  "identity/credentials.ts": ["credentials"], "identity/rotation.ts": ["credentials", "limits"], "identity/store.ts": ["credentials", "durable"], "identity/profile.ts": ["profile"],
  "policy/clock.ts": ["limits", "archive"], "policy/connector.ts": ["connector", "gate"], "policy/gate.ts": ["gate"], "policy/ledger.ts": ["ledger", "limits"], "policy/state.ts": ["release", "step-recovery"], "policy/keyring.ts": ["profile", "ledger"], "policy/signer.ts": ["assurance", "compat"], "policy/documents.ts": ["ledger", "refusals"], "policy/canonical.ts": ["compat"], "policy/shape.ts": ["compat", "ledger"], "policy/cursor.ts": ["inventory", "gate"],
  "posture/assess.ts": ["posture"], "posture/rules.ts": ["posture"], "posture/review.ts": ["review"], "posture/unavailable.ts": ["inventory"], "posture/from-inventory.ts": ["inventory"],
}; // prettier-ignore
const [KNOWN, REPORT] = ["safeguards.json", "safeguards.results.json"].map((n) => join(import.meta.dirname, n)) as [string, string];

type Job = Check & { readonly parts: readonly Removal[] };
const jobOf = (parts: readonly Removal[]): Job => ({ key: parts.map((r) => r.id).join("+"), members: parts.map((r) => r.id), module: parts[0]!.file, kind: parts.length > 1 ? "together" : parts[0]!.kind, parts });

async function attempt(folder: string, first: readonly string[]): Promise<Ran> {
  // A test that is stopped at its first failure cannot clean up. What it left goes with this folder.
  const temp = `${folder}-tmp`;
  rmSync(temp, { recursive: true, force: true });
  mkdirSync(temp);
  let peak = 0;
  for (const stage of [...first.map((n) => [n]), ...STAGES]) {
    let ran = await runTests(folder, stage, temp);
    peak = Math.max(peak, ran.peak_rss_kb ?? 0);
    // A busy machine can stop a test for once. Only what happens twice counts.
    if (!isAnswer({ key: "", ...ran })) ran = await runTests(folder, stage, temp);
    peak = Math.max(peak, ran.peak_rss_kb ?? 0);
    if (ran.outcome !== "quiet") return { ...ran, peak_rss_kb: peak || null };
  }
  return { outcome: "quiet", by: null, tests: [], reason: null, peak_rss_kb: peak || null };
}

/** Null outside of a repository, for example in an unpacked archive. */
function git(...args: string[]): string | null {
  try {
    return execFileSync("git", ["-C", ROOT, ...args], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
  } catch {
    return null;
  }
}
const whole = (text: string, what: string, from = 1): number => {
  const n = Number(text);
  if (!Number.isSafeInteger(n) || n < from) throw new Refused("bad_option", `${what} must be a whole number from ${from}`);
  return n;
};

/** Whatever explains each other stays together, so that every shard can judge its own pairs. */
function groups(jobs: readonly Job[]): Job[][] {
  const at = new Map<string, Job[]>();
  for (const job of jobs) {
    const one = [...new Set(job.members.map((id) => at.get(id)).filter((g) => g !== undefined))];
    const merged = [...one.flat(), job];
    for (const id of merged.flatMap((j) => j.members)) at.set(id, merged);
  }
  return [...new Set(at.values())];
}

interface Work { readonly state: string; readonly folder: string; readonly manifest: Manifest; readonly chosen: readonly Job[]; readonly jobs: number; readonly minutes: number } // prettier-ignore
async function runAll({ state, folder, manifest, chosen, jobs, minutes }: Work): Promise<void> {
  const print = manifest.candidate;
  const frozen = freezeManifest(folder, manifest);
  const before = readRecords(folder, manifest);
  dropDamaged(folder, before.damaged);
  for (const key of before.damaged) console.log(`DAMAGED: the result of ${key} cannot be read, and it is tried again`);
  const reused = chosen.filter((job) => isAnswer(before.records.get(job.key)));
  const left = chosen.filter((job) => !reused.includes(job));
  const others = readdirSync(state, { withFileTypes: true }).filter((e) => e.isDirectory() && e.name !== print.slice(0, 16)).length;
  console.log(`candidate ${print.slice(0, 16)} (${frozen}${frozen === "new" && others > 0 ? `, results of ${others} other candidates are not used` : ""}): ${chosen.length} checks, ${reused.length} of them done before`);
  if (left.length === 0) return;

  // The test that noticed a removal last time is asked first. A wrong hint costs time and changes no outcome.
  const last: Record<string, string> = existsSync(REPORT) ? { ...(JSON.parse(readFileSync(REPORT, "utf8")) as { noticed_by: Record<string, string> }).noticed_by } : {};
  for (const name of readdirSync(state)) if (name.endsWith(".jsonl")) for (const r of readResults(join(state, name)).values()) if (r.by) last[r.key] = r.by;

  const start = Date.now();
  const total = left.length;
  let ran = 0;
  const id = `${new Date(start).toISOString().replace(/[:.]/g, "-")}-${randomUUID().slice(0, 8)}`;
  const note = (finished: boolean): void => writeRun(folder, { id, started: new Date(start).toISOString(), jobs, planned: chosen.length, reused: reused.length, saved_ms: reused.reduce((sum, job) => sum + before.records.get(job.key)!.ms, 0), ran, wall_ms: Date.now() - start, peak_rss_kb: peakOfAll(), finished });
  note(false);
  const copies = new Set<string>();
  const clean = (): void => copies.forEach((copy) => [copy, `${copy}-tmp`].forEach((at) => rmSync(at, { recursive: true, force: true })));
  const end = (signal: NodeJS.Signals): never => {
    killAll();
    clean();
    process.exit(128 + constants.signals[signal]);
  };
  for (const signal of ["SIGINT", "SIGTERM"] as const) process.on(signal, end);

  let failed: unknown;
  let baseline: Promise<void> | undefined;
  const work = async (): Promise<void> => {
    const copy = mkdtempSync(join(tmpdir(), "gefi-safeguards-"));
    copies.add(copy);
    cpSync(ROOT, copy, { recursive: true, filter: (from) => !/\/(?:node_modules|dist|\.gefi-model)(\/|$)/.test(from.slice(ROOT.length)) });
    symlinkSync(join(ROOT, "node_modules"), join(copy, "node_modules"));
    // From here on only the copy counts, so an edit of the source during the run cannot get into a result.
    if (fingerprint(copy) !== print) throw new Refused("source_changed", "the source changed while it was copied");
    // Without this, tests that fail anyway would look as if they noticed everything. Each run asks again, because the
    // machine is not part of the candidate.
    baseline ??= (async () => {
      const begun = Date.now();
      const { outcome, by, tests, reason, peak_rss_kb } = await attempt(copy, []);
      if (outcome !== "quiet") throw new Refused(`baseline_${outcome}`, `with every safeguard in place, ${tests.join(", ") || "the tests"}: ${reason}. Nothing was tried`);
      writeRecord(folder, { key: BASELINE, candidate: print, outcome, by, tests, reason, ms: Date.now() - begun, peak_rss_kb });
    })();
    await baseline;
    for (let job = left.shift(); job && !failed && Date.now() < start + minutes * 60_000; job = left.shift()) {
      if (isAnswer(readRecord(folder, job.key) ?? undefined)) continue; // Another process was here meanwhile.
      const begun = Date.now();
      const touched = [...new Set(job.parts.map((r) => r.file))];
      const was = new Map(touched.map((file) => [file, readFileSync(join(copy, file), "utf8")]));
      for (const [file, original] of was) {
        let text = original;
        for (const r of job.parts.filter((x) => x.file === file).sort((a, b) => b.from - a.from)) text = text.slice(0, r.from) + r.put + text.slice(r.to);
        writeFileSync(join(copy, file), text);
      }
      const hint = last[job.key];
      const { outcome, by, tests, reason, peak_rss_kb } = await attempt(copy, hint && STAGES.flat().includes(hint) ? [hint] : touched.flatMap((f) => ABOUT[f] ?? []));
      for (const [file, original] of was) writeFileSync(join(copy, file), original);
      writeRecord(folder, { key: job.key, candidate: print, outcome, by, tests, reason, ms: Date.now() - begun, peak_rss_kb });
      if (by) addResult(join(state, `${print.slice(0, 16)}.jsonl`), { key: job.key, outcome, by });
      ran++;
      note(false);
      if (ran % 25 === 0) console.log(`${ran} of ${total} after ${Math.round((Date.now() - start) / 60_000)} minutes`);
    }
  };
  try {
    // All of them end before anything is removed or reported, also when one fails.
    await Promise.all(Array.from({ length: Math.min(jobs, left.length) }, () => work().catch((error: unknown) => void (failed ??= error))));
  } finally {
    clean();
    for (const signal of ["SIGINT", "SIGTERM"] as const) process.off(signal, end);
  }
  note(!failed && left.length === 0);
  if (failed) throw failed;
  if (fingerprint(ROOT) !== print) throw new Refused("source_changed", "the source changed meanwhile: these results are about the state before, and the new one has none");
}

/** What one removal is, for a person who has to decide about it. */
const shown = (job: Job): string => job.parts.map((r) => `${r.id} ${r.file}:${r.line} ${r.what.slice(0, 160)}`).join(" with ");
function print(sum: Summary, by: ReadonlyMap<string, Job>, records: ReadonlyMap<string, { readonly reason: string | null }>): void {
  for (const [name, keys] of [["NOT NOTICED", sum.open], ["HUNG", sum.hung], ["CRASHED", sum.crashed], ["EXPLAINED BUT NOTICED", sum.stale]] as const)
    for (const key of keys) console.log(`${name}: ${shown(by.get(key)!)}${records.get(key)?.reason ? ` (${records.get(key)!.reason})` : ""}`);
  if (sum.incomplete.length > 0) console.log(`INCOMPLETE PAIRS: ${sum.incomplete.length}`);
  const columns = ["planned", "executed", "detected", "explained", "unresolved", "unavailable"] as const;
  const row = (name: string, cells: readonly unknown[]): string => name.padEnd(26) + cells.map((c) => String(c).padStart(12)).join("");
  console.log(row("module", columns));
  for (const [name, counts] of Object.entries(sum.modules)) if (counts.planned > 0) console.log(row(name, columns.map((c) => counts[c])));
  console.log(JSON.stringify(sum.totals));
}

async function main(): Promise<number> {
  const { values: o } = parseArgs({ options: { jobs: { type: "string", default: "4" }, minutes: { type: "string", default: "100000" }, only: { type: "string" }, shard: { type: "string", default: "1/1" }, pairs: { type: "boolean" }, state: { type: "string" }, list: { type: "boolean" }, report: { type: "boolean" }, id: { type: "string", multiple: true } } });
  const all = FILES.flatMap(removals);
  if (o.list) {
    for (const r of all) console.log(`${r.id} ${r.file}:${r.line} ${r.kind} ${r.what.slice(0, 140)}`);
    return 0;
  }
  const by = new Map(all.map((r) => [r.id, r]));
  const entries = JSON.parse(readFileSync(KNOWN, "utf8")) as Known[];
  const known = new Map(entries.map((k) => [k.id, k]));
  const wrong = entries.filter((k) => !by.get(k.id)?.what.includes(k.what) || k.behind?.some((b) => !by.has(b)) || !CLASSES.includes(k.class) || !k.why || (k.behind && k.class !== "redundant") || known.get(k.id) !== k);
  for (const k of wrong) console.log(`WRONG ENTRY: ${k.id} ${k.what}`);

  const jobs = [...all.map((r) => jobOf([r])), ...entries.filter((k) => k.behind && !wrong.includes(k)).map((k) => jobOf([k.id, ...k.behind!].map((id) => by.get(id)!)))];
  const [shard, of] = o.shard.split("/").map((n) => whole(n, "each part of --shard")) as [number, number?];
  if (!of || shard > of) throw new Refused("bad_option", "--shard is written 1/4");
  const inShard = new Set(groups(jobs).filter((_, i) => i % of === shard - 1).flat());
  const asked = jobs.filter((job) => (!o.only || job.module === o.only) && (!o.id || o.id.includes(job.members[0]!)) && (!o.pairs || job.members.length > 1));
  // A pair says nothing without the results of its parts.
  const parts = new Set(asked.filter((job) => job.members.length > 1).flatMap((job) => job.members));
  const chosen = jobs.filter((job) => inShard.has(job) && (asked.includes(job) || parts.has(job.key)));
  if (chosen.length === 0) throw new Refused("nothing_chosen", "no removal fits these options");

  const state = resolve(o.state ?? join(ROOT, ".gefi-model/safeguards"));
  const manifest = manifestOf(ROOT, jobs.map(({ key, members, module, kind }) => ({ key, members, module, kind })), { commit: git("rev-parse", "HEAD"), tree: git("rev-parse", "HEAD:./") });
  const folder = join(state, manifest.candidate.slice(0, 16));
  if (!o.report) {
    // More at once than the machine has processors only makes tests run out of time.
    const most = Math.min(whole(o.jobs, "--jobs"), availableParallelism());
    await runAll({ state, folder, manifest, chosen, jobs: most, minutes: whole(o.minutes, "--minutes", 0) });
  }

  const { records, damaged } = readRecords(folder, manifest);
  const sum = reduce(chosen, records, entries, FILES);
  print(sum, new Map(jobs.map((job) => [job.key, job])), records);
  if (o.report) {
    const refuse = (code: string, why: string): never => { throw new Refused(code, `${why}. No report was written`); }; // prettier-ignore
    if (chosen.length !== jobs.length) refuse("partial_selection", "a report is about all removals");
    const frozen = readManifest(folder);
    if (!frozen) refuse("no_manifest", "this source was never run, or its manifest is damaged");
    if (manifestDigest(frozen!) !== manifestDigest(manifest)) refuse("other_manifest", "the source or the pairs changed since the last run");
    if (damaged.length > 0) refuse("damaged_results", `damaged: ${damaged.join(", ")}`);
    if (records.get(BASELINE)?.outcome !== "quiet") refuse("no_baseline", "the tests never passed with every safeguard in place");
    if (sum.not_run.length > 0) refuse("missing_results", `${sum.not_run.length} of ${jobs.length} have no result`);
    if (sum.incomplete.length > 0) refuse("incomplete_pairs", `incomplete: ${sum.incomplete.join(", ")}`);
    if (wrong.length + sum.stale.length > 0) refuse("stale_explanations", `safeguards.json is out of date for ${[...wrong.map((k) => k.id), ...sum.stale].join(", ")}`);
    writeReport(manifest, jobs, records, sum, known, readRuns(folder));
  }
  return sum.open.length + sum.stale.length + sum.incomplete.length + sum.totals.unavailable + wrong.length + damaged.length > 0 ? 1 : 0;
}

function writeReport(manifest: Manifest, jobs: readonly Job[], records: ReturnType<typeof readRecords>["records"], sum: Summary, known: ReadonlyMap<string, Known>, runs: readonly Run[]): void {
  const kept = [...jobs].sort((a, b) => (a.key < b.key ? -1 : 1)).map((job) => records.get(job.key)!);
  // The report itself and an installed or linked `node_modules` are not changes of the source.
  const dirty = git("status", "--porcelain", "--", ".", ":(exclude)node_modules", ":(exclude)tests/B/safeguards.results.json");
  const follow_ups = [...sum.open, ...sum.unproven, ...sum.hung, ...sum.crashed].map((key) => {
    const [job, entry] = [jobs.find((j) => j.key === key)!, known.get(key)];
    return { key, state: sum.unproven.includes(key) ? "unproven" : sum.open.includes(key) ? "open" : records.get(key)!.outcome, at: shown(job), next: entry?.why ?? (sum.open.includes(key) ? "Add a test that notices it, or explain it in safeguards.json" : "Find out why no test ends, and run it again") };
  });
  const report = {
    integration: "mock", independent_review: "not_run", complete: sum.totals.unavailable === 0,
    commit: git("rev-parse", "HEAD"), tree: git("rev-parse", "HEAD:./"), uncommitted_changes: dirty === null ? null : dirty !== "",
    source: manifest.candidate, manifest: manifestDigest(manifest), lock: manifest.lock, node: process.version, arch: process.arch,
    totals: sum.totals, outcomes: outcomeDigest(kept), modules: Object.fromEntries(Object.entries(sum.modules).map(([name, c]) => [name, Object.entries(c).map(([k, n]) => `${k} ${n}`).join(", ")])),
    follow_ups, explained_in_words_only: sum.for_review,
    effort: { checks_ms: kept.reduce((ms, r) => ms + r.ms, records.get(BASELINE)!.ms), runs: runs.map(({ id: _, ...run }) => run) },
    quiet: kept.filter((r) => r.outcome === "quiet").map((r) => r.key),
    noticed_by: Object.fromEntries(kept.filter((r) => r.by).map((r) => [r.key, r.by])),
    failures: Object.fromEntries(kept.filter((r) => r.outcome === "noticed").map((r) => [r.key, `${r.tests.join(", ")}: ${r.reason}`])),
  }; // prettier-ignore
  const made = `${REPORT}.${process.pid}.tmp`;
  writeFileSync(made, `${JSON.stringify(report, null, 1)}\n`);
  renameSync(made, REPORT);
}

if (import.meta.main) {
  try {
    process.exitCode = await main();
  } catch (error) {
    if (!(error instanceof Refused)) throw error;
    console.error(`REFUSED ${error.code}: ${error.message}`);
    process.exitCode = 2;
  }
}
