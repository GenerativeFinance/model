/**
 * Results of removed safeguards, one line each, so that a run that was stopped goes on where it ended.
 *
 * A file of results belongs to one fingerprint: everything that can change an outcome. With another source, another test
 * or another Node.js version there is another file, so results of two revisions can never look like one run.
 */
import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { canonical, sha256 } from "../../policy/canonical.ts";

/**
 * `noticed`: a test failed. `quiet`: all passed. `hung`: no test failed, but one did not end, also when tried again.
 * `by` is the test file that failed.
 */
export interface Result {
  readonly key: string;
  readonly outcome: "noticed" | "quiet" | "hung";
  readonly by: string | null;
}
export const OUTCOMES = ["noticed", "quiet", "hung"] as const;

/** Explanations, documents and earlier results change no outcome. */
const ASIDE = /^(?:node_modules|dist|\.gefi-model|notes|tests\/B\/safeguards\.json|tests\/B\/safeguards\.results\.json)(?:\/|$)|\.md$/;
export function fingerprint(root: string, node = process.version): string {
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
  return sha256(canonical([node, process.arch, ...files.sort().map((file) => [file, sha256(readFileSync(join(root, file)))])]));
}

/** Lines that were written whole. A last line that was cut short is dropped, and its job runs again. */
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
