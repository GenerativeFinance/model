import assert from "node:assert/strict";
import { test } from "node:test";
import { runGroup } from "./matrix.ts";

test("the restore cases through the whole connector all end as they have to, part 1 of 3", async (t) => {
  const { failed, distinct, run, required, providerCalls, ends } = await runGroup("restore", 0, 3);
  assert.deepEqual(failed, []);
  assert.ok(run * 3 >= required, `${run} of ${required / 3} cases`);
  assert.equal(distinct, run);
  t.diagnostic(JSON.stringify({ run, providerCalls, ends }));
});
