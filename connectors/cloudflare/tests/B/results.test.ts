/** The bookkeeping of the safeguard runs. A run that was stopped must not look finished, or like another source. */
import assert from "node:assert/strict";
import { appendFileSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test, type TestContext } from "node:test";
import { FILES, removals } from "./removals.ts";
import { addResult, type Check, dropDamaged, fingerprint, freezeManifest, type Known, type Manifest, manifestDigest, manifestOf, outcomeDigest, readManifest, readRecord, readRecords, readResults, type Recorded, reduce, Refused, type Result, writeRecord } from "./results.ts";
import { classify, failures, sanitized } from "./tap.ts";

function folder(t: TestContext): string {
  const made = mkdtempSync(join(tmpdir(), "gefi-results-"));
  t.after(() => rmSync(made, { recursive: true, force: true }));
  return made;
}

test("results are kept through a stop in the middle of a line, and the worse of two answers counts", (t) => {
  const path = join(folder(t), "deep", "results.jsonl");
  assert.equal(readResults(path).size, 0);
  addResult(path, { key: "a", outcome: "noticed", by: "ledger" });
  appendFileSync(path, '{"by":null,"key":"b","outc');
  addResult(path, { key: "c", outcome: "quiet", by: null });
  assert.deepEqual([...readResults(path).keys()], ["a", "c"], "b runs again, and c is not lost");
  addResult(path, { key: "a", outcome: "quiet", by: null });
  addResult(path, { key: "c", outcome: "noticed", by: "x" });
  assert.deepEqual([...readResults(path).values()].map((r) => r.outcome), ["quiet", "quiet"]);
  appendFileSync(path, '\n{"key":"d","outcome":"fine"}\n{"key":1,"outcome":"quiet"}\nnull\n');
  assert.equal(readResults(path).size, 2);
});

test("the digest of the outcomes depends on nothing but the outcomes", () => {
  const [a, b]: Result[] = [{ key: "a", outcome: "noticed", by: "one" }, { key: "b", outcome: "quiet", by: null }];
  assert.equal(outcomeDigest([a!, b!]), outcomeDigest([b!, { ...a!, by: "two" }]));
  assert.notEqual(outcomeDigest([a!, b!]), outcomeDigest([a!, { ...b!, outcome: "hung" }]));
});

test("a fingerprint changes with the source, the tests and the version, and not with documents or results", (t) => {
  const root = folder(t);
  for (const at of ["policy", "tests/B", ".gefi-model", "node_modules/x", "notes"]) mkdirSync(join(root, at), { recursive: true });
  const write = (at: string, text: string): void => writeFileSync(join(root, at), text);
  write("policy/a.ts", "1");
  const first = fingerprint(root);
  for (const at of ["notes/x.txt", "node_modules/x/index.js", ".gefi-model/x", "tests/B/safeguards.json", "tests/B/safeguards.results.json", "README.md"]) write(at, "x");
  assert.equal(fingerprint(root), first);
  assert.notEqual(fingerprint(root, "v0"), first);
  for (const at of ["policy/a.ts", "tests/B/b.test.ts", "tests/B/safeguards.json.ts"]) {
    const before = fingerprint(root);
    write(at, "2");
    assert.notEqual(fingerprint(root), before, at);
  }
});

test("every removal has a name of its own", () => {
  const ids = FILES.flatMap(removals).map((r) => r.id);
  assert.equal(new Set(ids).size, ids.length);
  assert.ok(ids.length > 600);
});

const [A, B, C] = ["aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc"] as const;
const check = (...members: string[]): Check => ({ key: members.join("+"), members, module: "policy/a.ts", kind: "gone" });
const record = (key: string, outcome: Recorded["outcome"], more: Partial<Recorded> = {}): Recorded => ({ key, candidate: "one", outcome, by: outcome === "noticed" ? "ledger" : null, tests: [], reason: null, ms: 5, peak_rss_kb: null, ...more });
const LISTED = { candidate: "one", checks: [check(A), check(B), check(A, B)] };
const refusal = (code: string) => (error: unknown): boolean => error instanceof Refused && error.code === code; // prettier-ignore

test("a result is whole or missing, and only a missing answer can be replaced", (t) => {
  const at = folder(t);
  writeRecord(at, record(A, "hung"));
  writeRecord(at, record(A, "crashed"));
  assert.equal(readRecord(at, A)?.outcome, "crashed");
  writeRecord(at, record(A, "noticed"));
  writeRecord(at, record(A, "noticed", { by: "other" }));
  writeRecord(at, record(A, "hung"));
  assert.deepEqual(readRecord(at, A), record(A, "noticed"));
  assert.deepEqual(readdirSync(join(at, "checks")), [`${A}.json`], "nothing else is left behind");
  writeFileSync(join(at, "checks", `${B}.json.x.tmp`), '{"key"');
  assert.deepEqual([...readRecords(at, LISTED).records.keys()], [A], "a write that was cut short is no result");
});

test("two answers that differ are refused, whichever came first", (t) => {
  for (const [first, second] of [["quiet", "noticed"], ["noticed", "quiet"]] as const) {
    const at = folder(t);
    writeRecord(at, record(A, first));
    writeRecord(at, record(A, second));
    assert.throws(() => readRecords(at, LISTED), refusal("conflicting_results"));
  }
});

test("a damaged result counts as missing, and one half of a conflict does not survive the other", (t) => {
  const at = folder(t);
  for (const key of [A, B]) writeRecord(at, record(key, "quiet"));
  writeRecord(at, record(A, "noticed"));
  const path = join(at, "checks", `${A}.noticed.json`);
  writeFileSync(path, readFileSync(path, "utf8").replace('"ms":5', '"ms":6'));
  const { records, damaged } = readRecords(at, LISTED);
  assert.deepEqual([[...records.keys()], damaged], [[B], [A]]);
  dropDamaged(at, damaged);
  assert.deepEqual(readdirSync(join(at, "checks")), [`${B}.json`]);
  for (const text of ["", "null", "{}", '{"key":"b']) {
    writeFileSync(join(at, "checks", `${B}.json`), text);
    assert.deepEqual(readRecords(at, LISTED).damaged, [B], text);
  }
});

test("results of another candidate, or of something that is not on the manifest, are refused", (t) => {
  const [one, two] = [folder(t), folder(t)];
  writeRecord(one, record(A, "noticed", { candidate: "two" }));
  assert.throws(() => readRecords(one, LISTED), refusal("mixed_candidates"));
  writeRecord(two, record(C, "noticed"));
  assert.throws(() => readRecords(two, LISTED), refusal("not_on_manifest"));
});

test("the manifest is sorted and complete, and it tells a retry from another candidate", (t) => {
  const [root, at] = [folder(t), folder(t)];
  for (const name of ["policy", "tests/B"]) mkdirSync(join(root, name), { recursive: true });
  for (const name of ["policy/a.ts", "tests/B/a.test.ts", "package-lock.json"]) writeFileSync(join(root, name), "1");
  const make = (checks: Check[], commit = "c1"): Manifest => manifestOf(root, checks, { commit, tree: null });
  const first = make([check(B), check(A, B), check(A)]);
  assert.deepEqual(first.checks.map((c) => c.key), [A, `${A}+${B}`, B]);
  assert.deepEqual([Object.keys(first.sources), Object.keys(first.tests)], [["package-lock.json", "policy/a.ts"], ["tests/B/a.test.ts"]]);
  assert.equal(first.lock, first.sources["package-lock.json"]);
  assert.deepEqual([first.candidate, first.runtime.node], [fingerprint(root), process.version]);
  assert.equal(manifestDigest(first), manifestDigest(make([check(A), check(B), check(A, B)], "c2")));

  assert.equal(freezeManifest(at, first), "new");
  assert.equal(freezeManifest(at, make([check(A), check(B), check(A, B)], "c2")), "retry");
  assert.equal(readManifest(at)?.commit, "c1", "a retry keeps the first one");
  assert.equal(freezeManifest(at, make([check(A), check(B)])), "other pairs");
  assert.throws(() => freezeManifest(at, make([check(A)])), refusal("wrong_revision"));
  writeFileSync(join(root, "policy/a.ts"), "2");
  assert.throws(() => freezeManifest(at, make([check(A), check(B)])), refusal("wrong_revision"));
  writeFileSync(join(at, "manifest.json"), "{");
  assert.equal(readManifest(at), null);
});

test("every check is counted once, and a pair explains nothing until all its parts have an answer", () => {
  const entries: Known[] = [{ id: A, class: "redundant", what: "", behind: [B], why: "x" }];
  const count = (outcomes: Record<string, Result["outcome"]>, known = entries, checks: readonly Check[] = LISTED.checks) => reduce(checks, new Map(Object.entries(outcomes).map(([key, outcome]) => [key, record(key, outcome)])), known);
  const pair = `${A}+${B}`;
  const good = count({ [A]: "quiet", [B]: "noticed", [pair]: "noticed" });
  assert.deepEqual([good.totals.planned, good.totals.detected, good.totals.explained, good.totals.unresolved, good.totals.unavailable], [3, 2, 1, 0, 0]);
  assert.deepEqual(good.modules["policy/a.ts"], { planned: 3, executed: 3, detected: 2, explained: 1, unresolved: 0, unavailable: 0 });
  const without: Record<string, Result["outcome"]>[] = [{ [A]: "quiet", [B]: "noticed" }, { [A]: "quiet", [pair]: "noticed" }, { [A]: "quiet", [B]: "hung", [pair]: "noticed" }, { [A]: "quiet", [B]: "noticed", [pair]: "crashed" }];
  for (const outcomes of without) {
    const sum = count(outcomes);
    assert.deepEqual([sum.incomplete, sum.open, sum.totals.explained, sum.totals.unavailable], [[pair], [A], 0, 1], JSON.stringify(outcomes));
  }
  assert.deepEqual(count({ [A]: "quiet", [B]: "noticed", [pair]: "quiet" }).open, [A, pair]);
  assert.deepEqual(count({ [A]: "noticed", [B]: "noticed", [pair]: "noticed" }).stale, [A]);

  const alone = [A, B, C].map((id) => check(id));
  const words = count({ [A]: "quiet", [B]: "quiet", [C]: "quiet" }, [{ id: A, class: "equivalent", what: "", why: "x" }, { id: B, class: "unproven", what: "", why: "x" }], alone);
  assert.deepEqual([words.for_review, words.unproven, words.open], [[A], [B], [C]]);
  const lost = count({ [A]: "hung", [B]: "crashed" }, [], alone).totals;
  assert.deepEqual([lost.hung, lost.crashed, lost.not_run, lost.unavailable, lost.executed], [1, 1, 1, 3, 0]);
});

const failed = (title: string, lines: string[], indent = ""): string => [`not ok 1 - ${title}`, "  ---", ...lines.map((l) => `  ${l}`), "  ...", ""].map((l) => (l ? indent + l : l)).join("\n");
const at = (file: string, type: string, ...more: string[]): string[] => [`location: '/copy/tests/B/${file}.test.ts:3:1'`, `failureType: '${type}'`, ...more];
test("a failed test, a test without an end, a dead process and a machine that is full are four things", () => {
  const ended = { code: 1, signal: null };
  const assertion = failed("child", at("ledger", "testCodeFailure", "error: |-", "  Expected 1", "  ", "  got 2", "code: 'ERR_ASSERTION'"), "    ");
  const text = `# Subtest: parent \\# 1\n    # Subtest: child\n${assertion}${failed("parent \\# 1", at("ledger", "subtestsFailed", "error: '1 subtest failed'"))}`;
  assert.deepEqual(classify(text, ended), { outcome: "noticed", by: "ledger", tests: ["ledger.test.ts > parent # 1 > child"], reason: "ERR_ASSERTION: Expected 1 got 2" });
  assert.deepEqual(failures(assertion.slice(0, -5)), [], "cut off in the middle");

  const slow = failed("slow", at("gate", "testTimeoutFailure", "error: 'test timed out after 100ms'", "code: 'ERR_TEST_FAILURE'"));
  const cancelled = failed("child", at("gate", "cancelledByParent", "error: 'x'"));
  const file = (exit: string, signal: string): string => `# Subtest: gate\n${failed("gate", at("gate", "testCodeFailure", `exitCode: ${exit}`, `signal: ${signal}`, "error: 'test failed'"))}`;
  const is = (what: string, end: Parameters<typeof classify>[1] = ended): string => classify(what, end).outcome;
  assert.equal(is(slow), "hung");
  assert.equal(is(cancelled + slow), "hung", "a child that its slow parent took along");
  assert.equal(is(cancelled), "noticed");
  assert.equal(is("", { code: null, signal: "SIGKILL", ended: "time" }), "hung");
  assert.equal(is("", { code: null, signal: "SIGKILL" }), "crashed");
  assert.equal(is(file("~", "'SIGKILL'")), "crashed");
  assert.equal(is(`# TypeError: at load\n${file("1", "~")}`), "noticed");
  assert.equal(classify(`# TypeError: at load\n${file("1", "~")}`, ended).reason, "TypeError: at load");
  assert.equal(is(`# Error [ERR_MODULE_NOT_FOUND]: Cannot find module\n${file("1", "~")}`), "crashed");
  assert.equal(is(failed("x", at("gate", "testCodeFailure", "error: 'no space'", "code: 'ENOSPC'"))), "crashed");
  assert.equal(is("# fail 0\n", { code: 0, signal: null }), "quiet");
  assert.equal(is("", { code: 0, signal: null }), "crashed", "no word about any test");
  assert.equal(is("# fail 0\n"), "crashed");
});

test("a reason holds no path of the machine and nothing like a credential, and stays readable", () => {
  assert.equal(sanitized("open '/home/someone/x/a.ts' and file:///tmp/copy/tests/B/a.test.ts:3:1"), "open '<path>' and <path>:3:1");
  assert.equal(sanitized("in /srv/copy-1/policy/a.ts", ["/srv/copy-1"]), "in <path>");
  assert.equal(sanitized(`Bearer abc and token: "xyz123" and ${"aB3".repeat(9)}`), "<redacted> and <redacted>\" and <redacted>");
  assert.equal(sanitized("ERR_ASSERTION: approval_reviewer_not_allowed\n  !==\n  approved 1/2"), "ERR_ASSERTION: approval_reviewer_not_allowed !== approved 1/2");
  assert.ok(sanitized("a b ".repeat(200)).length < 250);
  assert.ok(sanitized("\u{1f600}".repeat(200), [], 7).isWellFormed());
});
