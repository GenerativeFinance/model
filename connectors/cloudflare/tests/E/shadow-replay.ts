/** Repeat the committed synthetic suites without reusing patrol state or changing evaluator labels. */
import assert from "node:assert/strict";
import { evaluate } from "./evaluate.ts";
import { evaluatePatrol } from "./patrol-run.ts";

const windows = process.argv.slice(2);
for (const window of windows.length ? windows : ["1", "2", "5", "6"]) {
  assert.ok(["1", "2", "5", "6"].includes(window), "choose an incident or durable patrol window");
  const run = Number(window) < 5 ? evaluate : evaluatePatrol;
  const start = performance.now();
  const first = await run(window);
  const middle = performance.now();
  const second = await run(window);
  const done = performance.now();
  assert.equal(first.report["dataset"], second.report["dataset"]);
  assert.equal(first.report["results"], second.report["results"]);
  const { processingMilliseconds: _processing, medianMilliseconds: _median, ...same } = first.report;
  const { processingMilliseconds: _again, medianMilliseconds: _againMedian, ...replayed } = second.report;
  assert.deepEqual(same, replayed);
  process.stdout.write(`${JSON.stringify({
    ...same, independent: false, replayMatched: true,
    elapsedMs: [middle - start, done - middle].map((time) => Math.round(time)),
  })}\n`);
}
