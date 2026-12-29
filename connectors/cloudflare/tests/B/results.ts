/**
 * Results of removed safeguards, so that a run that was stopped goes on where it ended.
 *
 * Results belong to one fingerprint, the candidate: everything that can change an outcome. With another source, another
 * test or another Node.js version there is another folder, so results of two revisions can never look like one run:
 *
 *   <candidate>/manifest.json   what has to be tried, frozen before the first result
 *   <candidate>/checks/ID.json  one result each, written whole or not at all
 *   <candidate>/runs/ID.json    time and memory of one call of the program
 *   <candidate>.jsonl           which test noticed what. Only a hint for the next candidate, never evidence
 */
import { randomUUID } from "node:crypto";
import { appendFileSync, existsSync, linkSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { canonical, sha256 } from "../../policy/canonical.ts";

/**
 * `noticed`: a test failed. `quiet`: all passed. `hung`: no test failed, but one did not end. `crashed`: a process died,
 * or the machine lacked something. The last two say nothing about the safeguard, count only when they happen twice, and
 * are tried again by the next run.
 */
export const OUTCOMES = ["noticed", "quiet", "hung", "crashed"] as const;
export type Outcome = (typeof OUTCOMES)[number];
/** `by` is the test file that failed. */
export interface Result {
  readonly key: string;
  readonly outcome: Outcome;
  readonly by: string | null;
}

/** Explanations, documents and earlier results change no outcome. */
const ASIDE = /^(?:node_modules|dist|\.gefi-model|notes|tests\/B\/safeguards\.json|tests\/B\/safeguards\.results\.json)(?:\/|$)|\.md$/;
function filesOf(root: string): string[] {
  const files: string[] = [];
  const walk = (folder: string): void => {
    for (const entry of readdirSync(folder, { withFileTypes: true })) {
      const path = join(folder, entry.name);
      if (ASIDE.test(relative(root, path))) continue;
      if (entry.isDirectory()) walk(path);
      else if (entry.isFile()) files.push(relative(root, path));
    }
  };
  walk(root);
  return files.sort();
}
const digests = (root: string): [string, string][] => filesOf(root).map((file) => [file, sha256(readFileSync(join(root, file)))]);
const candidateOf = (files: readonly [string, string][], node: string): string => sha256(canonical([node, process.arch, ...files]));
export const fingerprint = (root: string, node = process.version): string => candidateOf(digests(root), node);

/** Hints. Lines that were written whole. A last line that was cut short is dropped, and its job runs again. */
export function readResults(path: string): Map<string, Result> {
  const found = new Map<string, Result>();
  if (!existsSync(path)) return found;
  for (const line of readFileSync(path, "utf8").split("\n")) {
    let one: Result;
    try {
      one = JSON.parse(line) as Result;
    } catch {
      continue;
    }
    if (typeof one?.key !== "string" || !OUTCOMES.includes(one.outcome)) continue;
    const before = found.get(one.key);
    // Two processes may try the same job. When they disagree, the tests are not steady, and the worse answer counts.
    if (!before || OUTCOMES.indexOf(one.outcome) > OUTCOMES.indexOf(before.outcome)) found.set(one.key, one);
  }
  return found;
}
/** The line break comes first, so that a line that was cut short before cannot spoil this one. */
export function addResult(path: string, { key, outcome, by }: Result): void {
  mkdirSync(dirname(path), { recursive: true });
  appendFileSync(path, `\n${canonical({ key, outcome, by })}\n`);
}
/** One digest for all outcomes. It does not depend on the order, the number of processes or which test was first. */
export const outcomeDigest = (results: Iterable<Result>): string => sha256(canonical([...results].map((r) => [r.key, r.outcome]).sort((a, b) => (a[0]! < b[0]! ? -1 : 1))));

/** Why results may not be used together. Nothing is repaired in silence. */
export class Refused extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

/** One thing to try: a removal alone, or with the controls behind it. The key is the ids, joined by "+". */
export interface Check {
  readonly key: string;
  readonly members: readonly string[];
  /** The source file of the first member. */
  readonly module: string;
  readonly kind: string;
}
export interface Manifest {
  readonly version: 1;
  readonly integration: "mock";
  readonly candidate: string;
  /** Where the source was when the manifest was frozen. A commit that changes documents only is the same candidate. */
  readonly commit: string | null;
  readonly tree: string | null;
  readonly runtime: { readonly node: string; readonly arch: string };
  readonly lock: string;
  readonly sources: Readonly<Record<string, string>>;
  readonly tests: Readonly<Record<string, string>>;
  readonly checks: readonly Check[];
}
const inOrder = <T>(list: readonly T[], of: (one: T) => string): T[] => [...list].sort((a, b) => (of(a) < of(b) ? -1 : of(a) > of(b) ? 1 : 0));
export function manifestOf(root: string, checks: readonly Check[], at: { readonly commit: string | null; readonly tree: string | null }): Manifest {
  const files = digests(root);
  const isTest = (file: string): boolean => file.startsWith("tests/");
  return {
    version: 1, integration: "mock", candidate: candidateOf(files, process.version), ...at, runtime: { node: process.version, arch: process.arch },
    lock: files.find(([file]) => file === "package-lock.json")?.[1] ?? "none",
    sources: Object.fromEntries(files.filter(([file]) => !isTest(file))), tests: Object.fromEntries(files.filter(([file]) => isTest(file))),
    checks: inOrder(checks, (c) => c.key),
  }; // prettier-ignore
}
/** The same for a retry, also after a commit that changes documents only. */
export const manifestDigest = ({ candidate, checks }: Manifest): string => sha256(canonical([candidate, checks]));

export interface Recorded extends Result {
  readonly candidate: string;
  readonly tests: readonly string[];
  readonly reason: string | null;
  readonly ms: number;
  readonly peak_rss_kb: number | null;
}
/** The baseline: the tests with every safeguard in place. */
export const BASELINE = "none";
export const isAnswer = (r: Result | undefined): r is Result => r?.outcome === "noticed" || r?.outcome === "quiet";

const sealed = (body: object): string => `${canonical({ ...body, digest: sha256(canonical(body)) })}\n`;
/** Null when the file is missing, was cut short or was changed afterwards. */
export function opened(path: string): Record<string, unknown> | null {
  try {
    const { digest, ...body } = JSON.parse(readFileSync(path, "utf8")) as Record<string, unknown>;
    return digest === sha256(canonical(body)) ? body : null;
  } catch {
    return null;
  }
}
function beside(path: string, body: object): string {
  mkdirSync(dirname(path), { recursive: true });
  const made = `${path}.${randomUUID()}.tmp`;
  writeFileSync(made, sealed(body), { flush: true });
  return made;
}
/** Whoever reads the path sees the old file or the new one, never a part of it. */
export const replaceFile = (path: string, body: object): void => renameSync(beside(path, body), path);

export const readManifest = (folder: string): Manifest | null => opened(join(folder, "manifest.json")) as Manifest | null;
/** Keeps the first manifest for a retry. Explanations may name other pairs meanwhile, but the removals must be the same. */
export function freezeManifest(folder: string, fresh: Manifest): "new" | "retry" | "other pairs" {
  const path = join(folder, "manifest.json");
  const old = readManifest(folder);
  if (old) {
    const alone = (m: Manifest): string => canonical(m.checks.filter((c) => c.members.length === 1));
    if (old.candidate !== fresh.candidate || alone(old) !== alone(fresh)) throw new Refused("wrong_revision", `the results in this folder belong to candidate ${old.candidate.slice(0, 16)}, and the source is ${fresh.candidate.slice(0, 16)}`);
    if (manifestDigest(old) === manifestDigest(fresh)) return "retry";
  }
  replaceFile(path, fresh);
  return old ? "other pairs" : "new";
}

const shaped = (r: Record<string, unknown> | null): r is Record<string, unknown> & Recorded =>
  r !== null && typeof r.key === "string" && typeof r.candidate === "string" && OUTCOMES.includes(r.outcome as Outcome) && Array.isArray(r.tests) && Number.isSafeInteger(r.ms);
const pathOf = (folder: string, key: string): string => join(folder, "checks", `${key}.json`);
export function readRecord(folder: string, key: string): Recorded | null {
  const one = opened(pathOf(folder, key));
  return shaped(one) && one.key === key ? one : null;
}
/**
 * One result, whole or not at all. An answer replaces a missing answer and never another answer: a second one that says
 * the same is dropped, and one that says something else is kept beside the first, for `readRecords` to refuse.
 */
export function writeRecord(folder: string, record: Recorded): void {
  const path = pathOf(folder, record.key);
  const made = beside(path, record);
  try {
    linkSync(made, path); // Fails when there is one, also when another process was faster by a moment.
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
    const before = readRecord(folder, record.key);
    if (!isAnswer(before ?? undefined)) return renameSync(made, path);
    if (isAnswer(record) && record.outcome !== before!.outcome) return renameSync(made, pathOf(folder, `${record.key}.${record.outcome}`));
  } finally {
    rmSync(made, { force: true });
  }
}
export interface Records {
  readonly records: ReadonlyMap<string, Recorded>;
  /** Keys with a file that cannot be read. They count as missing. */
  readonly damaged: readonly string[];
}
/** Everything in the folder, or a refusal when it does not belong together. */
export function readRecords(folder: string, { candidate, checks }: Pick<Manifest, "candidate" | "checks">): Records {
  const records = new Map<string, Recorded>();
  const damaged = new Set<string>();
  const known = new Set([BASELINE, ...checks.flatMap((c) => c.members)]);
  const at = join(folder, "checks");
  for (const name of existsSync(at) ? readdirSync(at).sort() : []) {
    if (!name.endsWith(".json")) continue; // The rest of a write that was cut short.
    const key = name.split(".")[0]!;
    const one = opened(join(at, name));
    if (!shaped(one) || one.key !== key) { damaged.add(key); continue; } // prettier-ignore
    if (one.candidate !== candidate) throw new Refused("mixed_candidates", `checks/${name} belongs to candidate ${one.candidate.slice(0, 16)}, and this is ${candidate.slice(0, 16)}`);
    if (!key.split("+").every((id) => known.has(id))) throw new Refused("not_on_manifest", `checks/${name} is not on the manifest`);
    const before = records.get(key);
    if (before && before.outcome !== one.outcome) throw new Refused("conflicting_results", `${key} is both ${before.outcome} and ${one.outcome}: the tests are not steady. Find out why, delete checks/${key}.* and run again`);
    records.set(key, one);
  }
  for (const key of damaged) records.delete(key);
  return { records, damaged: [...damaged] };
}
/** So that they are tried again. What lies beside a damaged file goes as well: it may have been one half of a conflict. */
export function dropDamaged(folder: string, damaged: readonly string[]): void {
  for (const name of damaged.length > 0 ? readdirSync(join(folder, "checks")) : []) if (damaged.includes(name.split(".")[0]!)) rmSync(join(folder, "checks", name));
}

export interface Run {
  readonly id: string;
  readonly started: string;
  readonly jobs: number;
  readonly planned: number;
  readonly reused: number;
  /** The time that the reused results took when they were made. */
  readonly saved_ms: number;
  readonly ran: number;
  readonly wall_ms: number;
  readonly peak_rss_kb: number | null;
  /** False when it was stopped, killed or refused. */
  readonly finished: boolean;
}
export const writeRun = (folder: string, run: Run): void => replaceFile(join(folder, "runs", `${run.id}.json`), run);
export function readRuns(folder: string): Run[] {
  const at = join(folder, "runs");
  const found = (existsSync(at) ? readdirSync(at) : []).filter((n) => n.endsWith(".json")).map((n) => opened(join(at, n)) as Run | null);
  return inOrder(found.filter((r) => r !== null), (r) => r.started);
}

export const CLASSES = ["equivalent", "redundant", "unproven"] as const;
export interface Known {
  readonly id: string;
  readonly class: (typeof CLASSES)[number];
  readonly what: string;
  /** Ids of the controls that refuse the same thing. Without this one and all of them, the tests must fail. */
  readonly behind?: readonly string[];
  readonly why: string;
}
/**
 * planned = executed + unavailable, executed = detected + explained + unresolved. A result without an answer is
 * unavailable: hung, crashed or not_run. Unresolved is `open` without a valid explanation, or `unproven`, a known gap.
 */
export interface Counts { planned: number; executed: number; detected: number; explained: number; unresolved: number; unavailable: number } // prettier-ignore
export interface Summary {
  readonly totals: Counts & { equivalent: number; redundant: number; unproven: number; open: number; hung: number; crashed: number; not_run: number };
  readonly modules: Record<string, Counts>;
  readonly open: string[];
  readonly unproven: string[];
  readonly hung: string[];
  readonly crashed: string[];
  readonly not_run: string[];
  /** Explained, but the tests do notice it. */
  readonly stale: string[];
  /** Pairs of which a part has no answer. They explain nothing. */
  readonly incomplete: string[];
  /** Explained in words only, with no pair that shows it. A reviewer has to agree. */
  readonly for_review: string[];
}
/** Reads results in no order and knows nothing of runs, so a run that was stopped comes to the same as one that was not. */
export function reduce(checks: readonly Check[], records: ReadonlyMap<string, Result>, entries: readonly Known[], modules: readonly string[] = []): Summary {
  const none = (): Counts => ({ planned: 0, executed: 0, detected: 0, explained: 0, unresolved: 0, unavailable: 0 });
  const known = new Map(entries.map((k) => [k.id, k]));
  const sum: Summary = {
    totals: { ...none(), equivalent: 0, redundant: 0, unproven: 0, open: 0, hung: 0, crashed: 0, not_run: 0 }, modules: Object.fromEntries(modules.map((m) => [m, none()])),
    open: [], unproven: [], hung: [], crashed: [], not_run: [], stale: [], incomplete: [], for_review: [],
  }; // prettier-ignore
  const whole = (members: readonly string[]): boolean => [members.join("+"), ...members].every((key) => isAnswer(records.get(key)));
  for (const { key, members, module } of inOrder(checks, (c) => c.key)) {
    const count = (name: keyof Counts): void => { sum.totals[name]++; (sum.modules[module] ??= none())[name]++; }; // prettier-ignore
    const list = (name: "open" | "unproven" | "hung" | "crashed" | "not_run"): void => { sum.totals[name]++; sum[name].push(key); }; // prettier-ignore
    const outcome = records.get(key)?.outcome ?? "not_run";
    const entry = members.length === 1 ? known.get(key) : undefined;
    count("planned");
    if (members.length > 1 && !whole(members)) sum.incomplete.push(key);
    if (outcome !== "noticed" && outcome !== "quiet") { count("unavailable"); list(outcome); continue; } // prettier-ignore
    count("executed");
    if (outcome === "noticed") {
      count("detected");
      if (entry) sum.stale.push(key);
      continue;
    }
    const pair = entry?.behind && [key, ...entry.behind];
    const shown = !pair || (whole(pair) && records.get(pair.join("+"))!.outcome === "noticed");
    if (entry && entry.class !== "unproven" && shown) {
      count("explained");
      sum.totals[entry.class]++;
      if (!pair) sum.for_review.push(key);
    } else {
      count("unresolved");
      list(entry?.class === "unproven" ? "unproven" : "open");
    }
  }
  return sum;
}
