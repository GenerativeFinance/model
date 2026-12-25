import assert from "node:assert/strict";
import { test } from "node:test";
import { CONTROLS, runGroup } from "./matrix.ts";

test("the authorization cases through the whole connector all end as they have to", async (t) => {
  const { failed, distinct, run, required, providerCalls, ends } = await runGroup("authorization");
  assert.deepEqual(failed, []);
  assert.ok(run >= required, `${run} of ${required} cases`);
  assert.equal(distinct, run);
  t.diagnostic(JSON.stringify({ run, providerCalls, ends }));
});

test("the same calls work without an attack", async () => {
  for (const { id, run } of CONTROLS) assert.equal((await run()).end, "allowed", id);
});
