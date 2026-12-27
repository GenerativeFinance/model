/**
 * Removes one safeguard at a time from a copy of this session's code and expects the tests to notice.
 *
 *   node tests/B/safeguards.ts [--jobs 4] [--only policy/ledger.ts] [--shard 1/4] [--list] [--pairs]
 *
 * The list is made from the source, so nobody chooses what is tried: every refusal that stands on its own
 * (`if (…) throw …`), and every part of a condition that ends in one. What the tests do not notice has to be explained
 * in `safeguards.json`, with the control that stands behind it. `--pairs` removes both together, and then the tests have
 * to notice. An entry without a control says why the removal changes nothing.
 */
import { spawn } from "node:child_process";
import { cpSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { sha256 } from "../../policy/canonical.ts";

const ROOT = join(import.meta.dirname, "../..");
const FILES = [
  "policy/ledger.ts", "policy/connector.ts", "policy/state.ts", "policy/gate.ts", "policy/keyring.ts", "policy/documents.ts", "policy/cursor.ts", "policy/signer.ts",
  "identity/profile.ts", "identity/credentials.ts", "identity/store.ts", "identity/rotation.ts", "audit/receipt.ts", "audit/checkpoint.ts", "audit/lines.ts", "audit/journal.ts", "audit/recovery.ts", "audit/register.ts", "audit/review.ts", "posture/assess.ts", "posture/from-inventory.ts", "posture/review.ts",
]; // prettier-ignore
/** From quick to slow. The first one that fails ends the search. */
const STAGES = [
  ["compat", "profile", "ledger", "reserve", "refusals", "ambiguous", "lifecycle"], ["chains", "writers", "inventory", "gate", "isolation", "assurance", "credentials"], ["review", "posture", "connector"], ["release", "recovery", "step-recovery", "tools"],
  ["attacks-steps", "attacks-approval"], ["attacks-release", "attacks-tools", "adversarial", "concurrency"],
]; // prettier-ignore

export interface Removal {
  readonly id: string;
  readonly file: string;
  readonly line: number;
  readonly what: string;
  readonly from: number;
  readonly to: number;
  readonly put: string;
}

/** The source with every string, regular expression and comment blanked out, position by position. */
function masked(text: string): string {
  return text.replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*|(?<=[(,=:!&|?[]\s*)\/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n[])+\/[a-z]*|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`/g, (m) => "_".repeat(m.length));
}
/** The position behind the bracket that closes the one at `open`, in masked source. */
function closing(text: string, open: number): number {
  let depth = 0;
  for (let i = open; i < text.length; i++) {
    if ("([{".includes(text[i]!)) depth++;
    else if (")]}".includes(text[i]!) && --depth === 0) return i + 1;
  }
  throw new Error("unbalanced");
}
/** The parts of a condition around `||`, or around `&&` when there is no `||`, with their positions. */
function parts(text: string, from: number, to: number): { readonly by: string; readonly at: readonly [number, number][] } {
  for (const by of ["||", "&&"]) {
    const at: [number, number][] = [];
    let start = from;
    for (let i = from; i < to; i++) {
      if ("([{".includes(text[i]!)) i = closing(text, i) - 1;
      else if (text.startsWith(by, i)) { at.push([start, i]); start = i + 2; i++; }
    }
    if (at.length > 0) return { by, at: [...at, [start, to]] };
  }
  return { by: "", at: [] };
}

const REFUSES = /^\s*(?:throw new Denied\(|bad\(\)|return bad\(\)|return false|return null|return "[a-z_]+";)/;
export function removals(file: string): Removal[] {
  const text = readFileSync(join(ROOT, file), "utf8");
  const bare = masked(text);
  const out: Removal[] = [];
  const add = (from: number, to: number, put: string): void => {
    const what = text.slice(from, to).replace(/\s+/g, " ").trim();
    const line = text.slice(0, from).split("\n").length;
    const same = out.filter((r) => r.what === what).length;
    out.push({ id: sha256(`${file} ${what} ${same}`).slice(0, 12), file, line, what, from, to, put });
  };
  for (const found of bare.matchAll(/(?<=[\s{])if \(/g)) {
    const open = found.index + 3;
    const end = closing(bare, open);
    if (!REFUSES.test(text.slice(end))) continue;
    const [from, to] = [open + 1, end - 1];
    add(from, to, "false");
    const { by, at } = parts(bare, from, to);
    // Without one part of an "or", that part no longer refuses. Without one part of an "and", more is refused: no hole.
    if (by === "||") for (const [a, b] of at) add(a, b, " false ");
  }
  return out;
}

interface Known {
  readonly id: string;
  readonly what: string;
  /** Ids of the controls that refuse the same thing. Without this one and all of them, the tests must fail. */
  readonly behind?: readonly string[];
  readonly why: string;
}

function run(folder: string, names: readonly string[]): Promise<boolean> {
  return new Promise((resolve) => {
    const { NODE_TEST_CONTEXT: _, ...env } = process.env;
    const child = spawn(process.execPath, ["--test", "--disable-warning=ExperimentalWarning", ...names.map((n) => join(folder, `tests/B/${n}.test.ts`))], { stdio: "ignore", env });
    const timer = setTimeout(() => child.kill("SIGKILL"), 120_000);
    child.on("exit", (code) => { clearTimeout(timer); resolve(code === 0); });
  });
}

async function main(): Promise<number> {
  const { values: o } = parseArgs({ options: { jobs: { type: "string", default: "4" }, only: { type: "string" }, shard: { type: "string", default: "1/1" }, list: { type: "boolean" }, pairs: { type: "boolean" }, id: { type: "string", multiple: true } } });
  const all = FILES.flatMap(removals);
  const known = new Map((JSON.parse(readFileSync(join(import.meta.dirname, "safeguards.json"), "utf8")) as Known[]).map((k) => [k.id, k]));
  const by = new Map(all.map((r) => [r.id, r]));
  const gone = [...known.values()].filter((k) => !by.has(k.id) || k.behind?.some((b) => !by.has(b)));
  for (const k of gone) console.log(`explained, but no longer in the source: ${k.id} ${k.what}`);
  if (o.list) for (const r of all) console.log(`${r.id} ${r.file}:${r.line} ${r.what.slice(0, 140)}`);
  const [shard, of] = o.shard.split("/").map(Number) as [number, number];
  const jobs: (readonly Removal[])[] = o.list ? [] : o.pairs
    ? [...known.values()].filter((k) => k.behind && by.has(k.id)).map((k) => [k.id, ...k.behind!].map((id) => by.get(id)!))
    : all.filter((r, i) => (!o.only || r.file === o.only) && (!o.id || o.id.includes(r.id)) && i % of === shard - 1).map((r) => [r]);
  const total = jobs.length;
  let noticed = 0;
  let checked = false;
  const open: string[] = [];
  const work = async (): Promise<void> => {
    const folder = mkdtempSync(join(tmpdir(), "gefi-safeguards-"));
    try {
      cpSync(ROOT, folder, { recursive: true, filter: (from) => !/node_modules|\/dist(\/|$)/.test(from.slice(ROOT.length)) });
      symlinkSync(join(ROOT, "node_modules"), join(folder, "node_modules"));
      // Without this, a runner that runs nothing would look like tests that notice nothing, or everything.
      if (!checked) {
        checked = true;
        const [probe] = STAGES[0]!;
        const whole = await run(folder, [probe!]);
        writeFileSync(join(folder, "policy/state.ts"), "throw new Error('broken on purpose');");
        const broken = await run(folder, [probe!]);
        cpSync(join(ROOT, "policy/state.ts"), join(folder, "policy/state.ts"));
        if (!whole || broken) throw new Error("the runner cannot tell a whole copy from a broken one");
      }
      for (let job = jobs.shift(); job; job = jobs.shift()) {
        const touched = [...new Set(job.map((r) => r.file))];
        for (const file of touched) {
          let text = readFileSync(join(ROOT, file), "utf8");
          for (const r of job.filter((x) => x.file === file).sort((a, b) => b.from - a.from)) text = text.slice(0, r.from) + r.put + text.slice(r.to);
          writeFileSync(join(folder, file), text);
        }
        let quiet = true;
        for (const stage of STAGES) if (quiet) quiet = await run(folder, stage);
        for (const file of touched) cpSync(join(ROOT, file), join(folder, file));
        const [first] = job;
        if (!quiet) noticed++;
        else if (!o.pairs && known.has(first!.id)) console.log(`explained: ${first!.id} ${first!.file}:${first!.line} ${known.get(first!.id)!.why}`);
        else { open.push(first!.id); console.log(`NOT NOTICED: ${job.map((r) => `${r.id} ${r.file}:${r.line} ${r.what.slice(0, 160)}`).join(" with ")}`); }
      }
    } finally {
      rmSync(folder, { recursive: true, force: true });
    }
  };
  await Promise.all(Array.from({ length: Number(o.jobs) }, work));
  if (!o.list) console.log(`${noticed} of ${total} noticed, ${total - noticed - open.length} explained, ${open.length} open`);
  return open.length + gone.length > 0 ? 1 : 0;
}
if (import.meta.main) process.exitCode = await main();
