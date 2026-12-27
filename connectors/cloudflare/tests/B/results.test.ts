/** The bookkeeping of the safeguard runs. A run that was stopped must not look finished, or like another source. */
import assert from "node:assert/strict";
import { appendFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test, type TestContext } from "node:test";
import { FILES, removals } from "./removals.ts";
import { addResult, fingerprint, outcomeDigest, readResults, type Result } from "./results.ts";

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
