import assert from "node:assert/strict";
import { test } from "node:test";
import { evaluateHistory } from "./evaluate-history.ts";

/** The full size of 50,000 runs in `bench-history.ts`. The checks are the same. */
test("every past state of a changing estate is answered as it was known then", async () => {
  const report = await evaluateHistory({ size: { workers: 60, stores: 80, records: 60, routes: 20, pages: 5 }, increments: 8, queries: 3000 });
  assert.equal(report["versions"], 9);
  for (const name of ["missing", "surplus", "graph_problems", "calls_outside_increment", "drift_errors", "false_removals", "state_errors", "search_errors", "walk_errors", "judge_errors", "leaks"]) assert.equal(report[name], 0, name);
});
