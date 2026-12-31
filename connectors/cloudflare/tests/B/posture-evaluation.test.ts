import assert from "node:assert/strict";
import { test } from "node:test";
import { runPostureEvaluation } from "./posture-evaluation.ts";

test("synthetic challenge matrix distinguishes findings, clean observations, and unknowns", (t) => {
  const { p50Ms, p95Ms, ...a } = runPostureEvaluation();
  const { p50Ms: _, p95Ms: __, ...b } = runPostureEvaluation();
  assert.deepEqual(a, b, "a second clean run gives the same evidence and classifications");
  assert.deepEqual(a.mismatches, []);
  assert.deepEqual(a.counts, { finding: 60, clean: 60, unknown: 60 });
  assert.equal(a.exactFinding, 60);
  assert.equal(a.falsePositive + a.falseClean, 0);
  t.diagnostic(JSON.stringify({ ...a, p50Ms, p95Ms }));
});
