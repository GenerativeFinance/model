import assert from "node:assert/strict";
import { test } from "node:test";
import { runGroup } from "./matrix.ts";

test("the interruption cases through the whole connector all end as they have to", async (t) => {
  const { failed, distinct, run, required, providerCalls, ends } = await runGroup("interruption");
  assert.deepEqual(failed, []);
  assert.ok(run >= required, `${run} of ${required} cases`);
  assert.equal(distinct, run);
  t.diagnostic(JSON.stringify({ run, providerCalls, ends }));
});
