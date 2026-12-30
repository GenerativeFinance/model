import assert from "node:assert/strict";
import { test } from "node:test";
import { plannedSuites, tapCounts } from "./defensive-matrix.ts";

test("the matrix derives a stable list of Session B regression files", () => {
  assert.deepEqual(plannedSuites([
    "tests/B/safeguards.test.ts", "tests/B/posture.test.ts", "tests/F/example.test.ts", "tests/B/credentials.test.ts", "tests/B/parity/run.ts",
  ]), ["credentials", "posture"]);
});

test("incomplete or inconsistent TAP summaries cannot supply a passing checkpoint", () => {
  const good = "# tests 2\n# pass 2\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n";
  assert.deepEqual(tapCounts(good), { tests: 2, passed: 2, failed: 0, cancelled: 0, skipped: 0, todo: 0 });
  for (const broken of [good.replace("# tests 2\n", ""), good.replace("# pass 2", "# pass 1"), good + "# fail 0\n"]) {
    assert.equal(tapCounts(broken), null);
  }
  assert.equal(tapCounts(good.replace("# pass 2", "# pass 1").replace("# skipped 0", "# skipped 1"))?.skipped, 1);
});
