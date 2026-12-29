/**
 * Runs test files of session B in a process group of their own, and says what came out: which test failed and why, or
 * that nothing can be said. A test that ran out of time and a process that died are not a test that failed.
 */
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import type { Outcome } from "./results.ts";

export interface Ran {
  readonly outcome: Outcome;
  /** The test file that failed. */
  readonly by: string | null;
  /** The tests seen to fail. The run ends with the first one, so there may be more. */
  readonly tests: readonly string[];
  readonly reason: string | null;
  readonly peak_rss_kb: number | null;
}
interface Failure {
  readonly file: string | null;
  readonly id: string;
  readonly reason: string;
  /** `after`: a parent failed only because of its child, or a child because its parent ended. */
  readonly sort: "failed" | "time" | "died" | "after";
}

const SECRETS = [
  /\b(?:bearer|basic)\s+\S+/gi,
  /\b(?:api[_-]?key|authorization|password|secret|token|x-auth-key)\b["']?\s*[:=]\s*["']?[^\s"',;]+/gi,
  /(?<![\w+/=.-])(?!(?:[a-z_.-]+|[A-Z_]+)(?![\w+/=.-]))[\w+/=.-]{20,}/g, // Long words that are neither all small letters nor all capitals.
];
/** Fit for a public report: no path of this machine, nothing that looks like a credential, one short line. */
export function sanitized(text: string, folders: readonly string[] = [], length = 240): string {
  let out = text;
  for (const at of [...folders, tmpdir(), homedir()].filter((f) => f.length > 1)) out = out.replaceAll(at, "<path>");
  out = out.replace(/(?:file:\/\/)?(?:<path>|(?<![\w.<])\/[\w.@+~-]+)(?:\/[\w.@+~-]+)+|\b[A-Za-z]:\\[^\s"']+/g, "<path>");
  for (const secret of SECRETS) out = out.replace(secret, "<redacted>");
  out = out.replace(/[\p{Cc}\p{Cf}\s]+/gu, " ").trim();
  return (out.length > length ? `${out.slice(0, length)}...` : out).toWellFormed();
}

/** What the machine lacks says nothing about a safeguard, even when it makes a test fail. */
const MACHINE = /\b(?:ENOSPC|ENOMEM|EMFILE|ENFILE|EAGAIN|EDQUOT|ERR_MODULE_NOT_FOUND|MODULE_NOT_FOUND|heap out of memory)\b/;
/** The failures in TAP output of Node.js. One that was cut off in the middle is left out. */
export function failures(text: string, folders: readonly string[] = []): Failure[] {
  const plain = (s: string): string => s.replace(/\\([#\\])/g, "$1");
  const out: Failure[] = [];
  for (const found of text.matchAll(/^( *)not ok \d+ - (.*)\n\1  ---\n([\s\S]*?)\n\1  \.\.\.$/gm)) {
    const [, indent, title, body] = found as unknown as [string, string, string, string];
    const field = (name: string): string => new RegExp(`^${indent}  ${name}: (.*)$`, "m").exec(body)?.[1]?.replace(/^(['"])(.*)\1$/, "$2") ?? "";
    const before = text.slice(0, found.index);
    // The parents were announced before, each with less space in front.
    const path: string[] = [];
    for (const { 1: space, 2: name } of before.matchAll(/^( *)# Subtest: (.*)$/gm)) path[space!.length / 4] = name!;
    const names = [...path.slice(0, indent.length / 4), title].map(plain);
    const at = /([\w.-]+)\.test\.ts:\d+:\d+$/.exec(field("location"))?.[1] ?? null;
    const whole = field("signal") !== ""; // The entry of a file, not of a test in it. The reason stands above it.
const noise = whole ? before.slice(before.lastIndexOf("\n  ...\n") + 1).split("\n").filter((l) => /^#(?! Subtest: )/.test(l)).join("\n") : "";
    const error = field("error");
    const said = whole ? (/^# (\w*Error\b.*)$/m.exec(noise)?.[1] ?? error) : error === "|-" ? (new RegExp(`^${indent}  error: \\|-\\n((?:${indent}    .*(?:\\n|$)|\\s*\\n)*)`, "m").exec(body)?.[1] ?? "") : error;
    const [type, code, signal] = [field("failureType"), field("code"), field("signal")];
    const died = (whole && signal !== "~") || MACHINE.test(code) || (whole && MACHINE.test(noise));
    const reason = `${code && code !== "ERR_TEST_FAILURE" ? `${code}: ` : ""}${whole && signal !== "~" ? `ended by ${signal}` : said}`;
    out.push({
      file: at,
      id: sanitized([...(at ? [`${at}.test.ts`] : []), ...(whole ? [] : names)].join(" > "), folders),
      reason: sanitized(reason, folders),
      sort: died ? "died" : type === "testTimeoutFailure" ? "time" : type === "subtestsFailed" || type === "cancelledByParent" ? "after" : "failed",
    });
  }
  return out;
}

export interface Ended {
  readonly code: number | null;
  readonly signal: string | null;
  /** This program ended it, because the time was over or because one failure is enough. */
  readonly ended?: "time" | "enough" | undefined;
  readonly folders?: readonly string[];
}
export function classify(text: string, { code, signal, ended, folders = [] }: Ended): Omit<Ran, "peak_rss_kb"> {
  const all = failures(text, folders);
  const say = (outcome: Outcome, list: readonly Failure[], reason: string | null = list[0]?.reason ?? null): Omit<Ran, "peak_rss_kb"> => ({ outcome, by: outcome === "noticed" ? (list.find((f) => f.file)?.file ?? null) : null, tests: [...new Set(list.map((f) => f.id))].slice(0, 5), reason });
  const of = (sort: Failure["sort"]): Failure[] => all.filter((f) => f.sort === sort);
  if (of("died").length > 0) return say("crashed", of("died"));
  if (of("failed").length > 0) return say("noticed", of("failed"));
  if (of("time").length > 0 || ended === "time") return say("hung", of("time"), of("time")[0]?.reason ?? "no end within the time for one group of tests");
  if (signal !== null) return say("crashed", [], `the test runner was ended by ${signal}`);
  if (of("after").length > 0) return say("noticed", of("after"));
  if (code === 0 && /^# fail 0$/m.test(text)) return say("quiet", []);
  return say("crashed", [], `the test runner ended with ${code} and named no failed test`);
}

/** Memory in use by a process and everything below it, in KiB. Shared pages count once for each process. Linux only. */
function memory(pid: number): number {
  let own = 0;
  try {
    own = Number(/^VmRSS:\s+(\d+)/m.exec(readFileSync(`/proc/${pid}/status`, "utf8"))?.[1] ?? 0);
    const below = readFileSync(`/proc/${pid}/task/${pid}/children`, "utf8").trim().split(/\s+/).filter(Boolean);
    return below.reduce((sum, child) => sum + memory(Number(child)), own);
  } catch {
    return own; // Some hosts expose process status but do not expose the children list.
  }
}
const live = new Map<number, number>();
let peak = 0;
/** The most that this program and all its tests used at one time, as far as the samples show. */
export const peakOfAll = (): number | null => (peak > 0 ? peak : null);
const kill = (pid: number): void => { try { process.kill(-pid, "SIGKILL"); } catch { /* it has just ended */ } }; // prettier-ignore
/** The whole group each time, or the processes of the single files would go on. */
export const killAll = (): void => [...live.keys()].forEach(kill);

export function runTests(folder: string, names: readonly string[], temp = tmpdir(), limit = 180_000): Promise<Ran> {
  return new Promise((resolve) => {
    const { NODE_TEST_CONTEXT: _, ...own } = process.env;
    const env = { ...own, TMPDIR: temp };
    const child = spawn(process.execPath, ["--test", "--test-reporter=tap", "--disable-warning=ExperimentalWarning", ...names.map((n) => join(folder, `tests/B/${n}.test.ts`))], { stdio: ["ignore", "pipe", "ignore"], env, detached: true });
    let [text, most, sampled] = ["", 0, 0];
    let ended: Ended["ended"];
    const pid = child.pid;
    const sample = (): void => {
      if (pid === undefined || Date.now() - sampled < 50) return;
      sampled = Date.now();
      const now = memory(pid);
      live.set(pid, now);
      most = Math.max(most, now);
      if (now > 0) peak = Math.max(peak, [...live.values()].reduce((a, b) => a + b, process.memoryUsage.rss() >> 10));
    };
    const stop = (why: "time" | "enough"): void => { ended ??= why; if (pid !== undefined) kill(pid); }; // prettier-ignore
    if (pid !== undefined) live.set(pid, 0);
    child.stdout.setEncoding("utf8").on("data", (part: string) => {
      text += part;
      sample();
      if (!ended && /^ *not ok/m.test(text) && failures(text).some((f) => f.sort === "failed" || f.sort === "died")) stop("enough");
    });
    const [timer, sampler] = [setTimeout(() => stop("time"), limit), setInterval(sample, 200)];
    const done = (ran: Omit<Ran, "peak_rss_kb">): void => {
      clearTimeout(timer);
      clearInterval(sampler);
      if (pid !== undefined) live.delete(pid);
      resolve({ ...ran, peak_rss_kb: most || null });
    };
    child.on("error", (error) => done({ outcome: "crashed", by: null, tests: [], reason: sanitized(`the test runner did not start: ${error.message}`, [folder]) }));
    child.on("close", (code, signal) => done(classify(text, { code, signal, ended, folders: [folder] })));
  });
}
