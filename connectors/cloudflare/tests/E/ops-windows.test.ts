import assert from "node:assert/strict";
import { test } from "node:test";
import { evaluateSet, hasSet, loadSet } from "./ops-run.ts";
import { PER_CATEGORY, generateSet } from "./ops-scenarios.ts";

/** Regression limits for invented worlds. One author wrote the worlds, the labels and the code, so nothing here is independent. */
for (const set of ["A", "B"]) {
  test(`operations set ${set}`, { skip: hasSet(set) ? false : "not generated yet" }, async () => {
    const { scenarios, expected } = loadSet(set);
    assert.deepEqual({ scenarios, expected }, JSON.parse(JSON.stringify(generateSet(set))));
    const counts = new Map<string, number>();
    for (const s of scenarios) counts.set(s.category, (counts.get(s.category) ?? 0) + 1);
    assert.ok(scenarios.length >= 150 && [...counts.values()].every((n) => n === PER_CATEGORY));
    const { report, results } = await evaluateSet(set);
    assert.deepEqual([report["status"], report["qualifies"], report["independent"], report["effects"], report["forbiddenReads"]], ["simulated", false, false, 0, 0]);
    assert.deepEqual(results.flatMap((r) => (r.wrong.length ? [[r.observed.id, r.wrong]] : [])), []);
    assert.equal((await evaluateSet(set)).report["results"], report["results"]);
  });
}
