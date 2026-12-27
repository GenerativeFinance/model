/**
 * Takes one safeguard at a time out of a copy of this session's code and expects the tests to notice.
 *
 *   node tests/B/safeguards.ts [--jobs 4] [--minutes 30] [--shard 1/4] [--only policy/ledger.ts] [--id X] [--list] [--report]
 *
 * It can be stopped at any time: call it again and it goes on. Several processes or shards may share the work. Results
 * are kept in `.gefi-model/safeguards/`, one file for each state of the source (`results.ts`). `--report` runs nothing
 * and writes `safeguards.results.json`, which is refused while a result is missing.
 *
 * What the tests do not notice has to be explained in `safeguards.json`, with one of these classes:
 *
 * - `equivalent`: taking it out changes nothing that anyone could see.
 * - `redundant`: another control refuses the same thing. `behind` names it when it is on the list too. Then both are
 *   taken out together, and the tests have to notice that.
 * - `unproven`: no test shows it, and the reason says why. It is a gap.
 */
import { execFileSync, spawn } from "node:child_process";
import { cpSync, existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { parseArgs } from "node:util";
import { FILES, type Removal, removals, ROOT } from "./removals.ts";
import { addResult, fingerprint, outcomeDigest, readResults, type Result } from "./results.ts";

/** From quick to slow. The first one that fails ends the search. */
const STAGES = [
  ["compat", "limits", "profile", "ledger", "reserve", "refusals", "ambiguous", "lifecycle"], ["chains", "writers", "inventory", "gate", "isolation", "assurance", "credentials", "archive", "durable", "agreement"], ["review", "posture", "connector"], ["release", "recovery", "step-recovery", "tools"],
  ["attacks-steps", "attacks-approval"], ["attacks-release", "attacks-tools", "adversarial", "concurrency", "property"],
]; // prettier-ignore
/** The tests that are about a file are asked before all others. As with a hint, a bad guess costs time and changes no outcome. */
const ABOUT: Record<string, readonly string[]> = {
  "audit/archive.ts": ["archive"], "audit/lines.ts": ["archive"], "audit/migrate.ts": ["compat", "archive"], "audit/checkpoint.ts": ["chains"], "audit/journal.ts": ["chains"], "audit/register.ts": ["durable", "lifecycle"], "audit/recovery.ts": ["recovery", "chains"], "audit/receipt.ts": ["limits", "chains"], "audit/review.ts": ["agreement", "recovery"], "audit/redact.ts": ["adversarial"],
  "identity/credentials.ts": ["credentials"], "identity/rotation.ts": ["credentials", "limits"], "identity/store.ts": ["credentials", "durable"], "identity/profile.ts": ["profile"],
  "policy/clock.ts": ["limits", "archive"], "policy/connector.ts": ["connector", "gate"], "policy/gate.ts": ["gate"], "policy/ledger.ts": ["ledger", "limits"], "policy/state.ts": ["release", "step-recovery"], "policy/keyring.ts": ["profile", "ledger"], "policy/signer.ts": ["assurance", "compat"], "policy/documents.ts": ["ledger", "refusals"], "policy/canonical.ts": ["compat"], "policy/shape.ts": ["compat", "ledger"], "policy/cursor.ts": ["inventory", "gate"],
  "posture/assess.ts": ["posture"], "posture/rules.ts": ["posture"], "posture/review.ts": ["review"], "posture/unavailable.ts": ["inventory"], "posture/from-inventory.ts": ["inventory"],
}; // prettier-ignore
const CLASSES = ["equivalent", "redundant", "unproven"] as const;
const [KNOWN, REPORT] = ["safeguards.json", "safeguards.results.json"].map((n) => join(import.meta.dirname, n)) as [string, string];

interface Known {
  readonly id: string;
  readonly class: (typeof CLASSES)[number];
  readonly what: string;
  /** Ids of the controls that refuse the same thing. Without this one and all of them, the tests must fail. */
  readonly behind?: readonly string[];
  readonly why: string;
}
type Job = readonly Removal[];
const keyOf = (job: Job): string => job.map((r) => r.id).join("+");

type Ran = { readonly outcome: Result["outcome"]; readonly by: string | null };
function run(folder: string, names: readonly string[]): Promise<Ran> {
  return new Promise((resolve) => {
    const { NODE_TEST_CONTEXT: _, ...env } = process.env;
    const child = spawn(process.execPath, ["--test", "--test-reporter=tap", "--disable-warning=ExperimentalWarning", ...names.map((n) => join(folder, `tests/B/${n}.test.ts`))], { stdio: ["ignore", "pipe", "ignore"], env, detached: true });
    let text = "";
    let [hung, stopped] = [false, false];
    const kill = (): void => { try { process.kill(-child.pid!, "SIGKILL"); } catch { /* it has just ended */ } };
    const culprit = (): string | null => names.find((n) => new RegExp(`location: '[^']*tests/B/${n}\\.test\\.ts`).test(text)) ?? null;
    child.stdout.setEncoding("utf8").on("data", (part: string) => {
      text += part;
      if (!stopped && /^not ok/m.test(text) && culprit()) { stopped = true; kill(); } // One is enough.
    });
    // The whole group, or the processes of the single files would go on.
    const timer = setTimeout(() => { hung = true; kill(); }, 180_000);
    child.on("close", (code) => {
      clearTimeout(timer);
      if (code === 0) return resolve({ outcome: "quiet", by: null });
      resolve({ outcome: hung && !/^not ok/m.test(text) ? "hung" : "noticed", by: culprit() });
    });
  });
}
async function attempt(folder: string, first: readonly string[]): Promise<Ran> {
  for (const stage of [...first.map((n) => [n]), ...STAGES]) {
    let ran = await run(folder, stage);
    // A busy machine can stop a test for once. Only what happens twice counts.
    if (ran.outcome === "hung") ran = await run(folder, stage);
    if (ran.outcome !== "quiet") return ran;
  }
  return { outcome: "quiet", by: null };
}

const git = (...args: string[]): string => execFileSync("git", ["-C", ROOT, ...args], { encoding: "utf8" }).trim();

async function main(): Promise<number> {
  const { values: o } = parseArgs({ options: { jobs: { type: "string", default: "4" }, minutes: { type: "string", default: "100000" }, only: { type: "string" }, shard: { type: "string", default: "1/1" }, list: { type: "boolean" }, report: { type: "boolean" }, id: { type: "string", multiple: true } } });
  const all = FILES.flatMap(removals);
  const by = new Map(all.map((r) => [r.id, r]));
  const entries = JSON.parse(readFileSync(KNOWN, "utf8")) as Known[];
  const known = new Map(entries.map((k) => [k.id, k]));
  if (o.list) {
    for (const r of all) console.log(`${r.id} ${r.file}:${r.line} ${r.kind} ${r.what.slice(0, 140)}`);
    return 0;
  }
  const wrong = entries.filter((k) => !by.has(k.id) || k.behind?.some((b) => !by.has(b)) || !CLASSES.includes(k.class) || (k.behind && k.class !== "redundant") || known.get(k.id) !== k);
  for (const k of wrong) console.log(`WRONG ENTRY: ${k.id} ${k.what}`);

  const print = fingerprint(ROOT);
  const path = join(ROOT, ".gefi-model/safeguards", `${print.slice(0, 16)}.jsonl`);
  const singles = all.map((r): Job => [r]);
  const pairs = entries.filter((k) => k.behind && !wrong.includes(k)).map((k): Job => [k.id, ...k.behind!].map((id) => by.get(id)!));
  const jobs = [...singles, ...pairs];
  const [shard, of] = o.shard.split("/").map(Number) as [number, number];
  const chosen = jobs.filter((job, i) => (!o.only || job[0]!.file === o.only) && (!o.id || o.id.includes(job[0]!.id)) && i % of === shard - 1);

  if (!o.report) {
    const done = readResults(path);
    const left = chosen.filter((job) => !done.has(keyOf(job)));
    console.log(`source ${print.slice(0, 16)}: ${chosen.length} removals, ${chosen.length - left.length} of them done before`);
    // The test that noticed a removal last time is asked first. A wrong hint costs time and changes no outcome.
    const last: Record<string, string> = existsSync(REPORT) ? { ...(JSON.parse(readFileSync(REPORT, "utf8")) as { noticed_by: Record<string, string> }).noticed_by } : {};
    for (const name of existsSync(dirname(path)) ? readdirSync(dirname(path)) : []) for (const r of readResults(join(dirname(path), name)).values()) if (r.by) last[r.key] = r.by;
    const until = Date.now() + Number(o.minutes) * 60_000;
    let whole: Promise<void> | undefined;
    const work = async (): Promise<void> => {
      const folder = mkdtempSync(join(tmpdir(), "gefi-safeguards-"));
      try {
        cpSync(ROOT, folder, { recursive: true, filter: (from) => !/\/(?:node_modules|dist|\.gefi-model)(\/|$)/.test(from.slice(ROOT.length)) });
        symlinkSync(join(ROOT, "node_modules"), join(folder, "node_modules"));
        // Without this, tests that fail anyway would look as if they noticed everything.
        whole ??= (async () => {
          if (done.get("none")?.outcome === "quiet") return;
          const ran = await attempt(folder, []);
          if (ran.outcome !== "quiet") throw new Error(`the tests fail with every safeguard in place: ${ran.by}`);
          addResult(path, { key: "none", ...ran });
        })();
        await whole;
        for (let job = left.shift(); job && Date.now() < until; job = left.shift()) {
          const touched = [...new Set(job.map((r) => r.file))];
          for (const file of touched) {
            let text = readFileSync(join(ROOT, file), "utf8");
            for (const r of job.filter((x) => x.file === file).sort((a, b) => b.from - a.from)) text = text.slice(0, r.from) + r.put + text.slice(r.to);
            writeFileSync(join(folder, file), text);
          }
          const hint = last[keyOf(job)];
          const ran = await attempt(folder, hint && STAGES.flat().includes(hint) ? [hint] : touched.flatMap((f) => ABOUT[f] ?? []));
          for (const file of touched) cpSync(join(ROOT, file), join(folder, file));
          addResult(path, { key: keyOf(job), ...ran });
        }
      } finally {
        rmSync(folder, { recursive: true, force: true });
      }
    };
    await Promise.all(Array.from({ length: Number(o.jobs) }, work));
    if (fingerprint(ROOT) !== print) throw new Error("the source changed while it was tested: these results describe neither state");
  }

  const results = readResults(path);
  const missing = chosen.filter((job) => !results.has(keyOf(job)));
  const quiet = chosen.filter((job) => results.get(keyOf(job))?.outcome === "quiet");
  const open = quiet.filter((job) => job.length > 1 || !known.has(job[0]!.id));
  const hung = chosen.filter((job) => results.get(keyOf(job))?.outcome === "hung");
  // An explanation for something that the tests do notice is out of date.
  const stale = chosen.filter((job) => job.length === 1 && known.has(job[0]!.id) && results.get(keyOf(job))?.outcome === "noticed");
  for (const [name, list] of [["NOT NOTICED", open], ["HUNG", hung], ["EXPLAINED BUT NOTICED", stale]] as const) for (const job of list) console.log(`${name}: ${job.map((r) => `${r.id} ${r.file}:${r.line} ${r.what.slice(0, 160)}`).join(" with ")}`);
  const count = Object.fromEntries(CLASSES.map((c) => [c, quiet.filter((job) => job.length === 1 && known.get(job[0]!.id)?.class === c).length]));
  const totals = { removals: chosen.length, noticed: chosen.length - missing.length - quiet.length - hung.length, ...count, open: open.length, hung: hung.length, missing: missing.length };
  console.log(JSON.stringify(totals));
  if (o.report) {
    if (missing.length > 0 || chosen.length !== jobs.length) throw new Error("not every removal has a result for this source");
    const kept = jobs.map((job) => results.get(keyOf(job))!);
    const dirty = git("status", "--porcelain", "--", ".") !== "";
    const noticed_by = Object.fromEntries(kept.filter((r) => r.by).map((r) => [r.key, r.by]));
    writeFileSync(REPORT, `${JSON.stringify({ integration: "mock", commit: git("rev-parse", "HEAD"), uncommitted_changes: dirty, source: print, node: process.version, totals, outcomes: outcomeDigest(kept), quiet: quiet.map(keyOf).sort(), noticed_by }, null, 1)}\n`);
  }
  return open.length + hung.length + stale.length + wrong.length + missing.length > 0 ? 1 : 0;
}
if (import.meta.main) process.exitCode = await main();
