import assert from "node:assert/strict";
import { test } from "node:test";
import { certify } from "../../release/certification/certify.ts";
import { SCENARIOS } from "../../release/certification/scenarios.ts";

test("every rehearsal ends as stated, twice, with the same evidence", () => {
  const evidence = certify();
  assert.deepEqual(evidence.scenarios.filter((item) => !item.passed), []);
  assert.equal(evidence.statement, "rehearsals_passed");
  assert.equal(evidence.duplicateEffects, 0);
  assert.equal(certify().digest, evidence.digest);
  for (const [group, count] of [["deployment", 20], ["recovery", 10], ["authorization", 100]] as const) {
    assert.ok((evidence.groups[group] as { passed: number }).passed >= count, group);
  }
});

test("the evidence says what it is not", () => {
  const evidence = certify(SCENARIOS.slice(0, 1));
  assert.deepEqual([evidence.integration, evidence.qualifies, evidence.readiness.statement], ["simulated", false, "not_ready"]);
  assert.ok(evidence.readiness.missing.every((item) => item.status === "not_run" || item.status === "unavailable"));
  assert.equal(evidence.statement, "rehearsals_failed"); // Too few of them.
});

test("one wrong outcome or one crash fails the whole run", () => {
  const wrong = SCENARIOS.map((item, index) => (index === 3 ? { ...item, expected: { ...item.expected, commands: 99 } } : item));
  assert.equal(certify(wrong).statement, "rehearsals_failed");
  const broken = SCENARIOS.map((item, index) => (index === 3 ? { ...item, run: () => { throw new Error("broken"); } } : item));
  const evidence = certify(broken);
  assert.deepEqual([evidence.statement, evidence.scenarios[3]!.observed], ["rehearsals_failed", { error: "broken" }]);
  assert.throws(() => certify([SCENARIOS[0]!, SCENARIOS[0]!]));
});
