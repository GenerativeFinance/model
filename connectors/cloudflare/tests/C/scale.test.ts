import assert from "node:assert/strict";
import { test } from "node:test";
import { scan, seeded } from "./cloud.ts";
import { difference, evaluate, keysOf } from "./evaluate.ts";
import { buildWorld } from "./world.ts";

/** Timings are only printed by `bench.ts`. A test that fails on a slow machine would say nothing about the code. */
test("ten thousand resources reconcile without loss, duplicates or foreign data", async () => {
  const report = await evaluate({ walks: 100, negatives: 1000, faultRounds: 2 });
  assert.ok((report["resources"] as number) >= 10_000);
  for (const name of [
    "missing", "surplus", "duplicate_refs", "graph_problems", "foreign_leaks", "repeat_differences", "pagination_errors", "search_errors",
    "walk_errors", "drift_errors", "false_removals", "false_complete", "cross_scope_answers",
  ]) assert.equal(report[name], 0, name);
  assert.ok((report["broken_responses"] as number) > 50);
});

test("the full allowed inventory is found in 100 estates of different shapes", async () => {
  for (let index = 0; index < 100; index += 1) {
    const random = seeded(index);
    const upTo = (max: number): number => 1 + Math.floor(random() * max);
    const world = buildWorld({ workers: 12 + upTo(4), stores: upTo(12), records: upTo(30), routes: upTo(12), pages: upTo(5) }, upTo(20));
    const { snapshot } = await scan(world);
    assert.deepEqual(difference(world.ledger, keysOf(snapshot)), { missing: 0, surplus: 0 }, `estate ${index}`);
    const text = JSON.stringify(snapshot);
    assert.ok(!world.foreign.some((name) => text.includes(name)));
  }
});
