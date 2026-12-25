import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { decideRun } = await load("licences");
test("run decision", async () => {
  const decide = (state, ends_at = 100) => decideRun({
    licencesFor: async () => [{ organization_id: "o", model_id: "m", state, ends_at, run_limit: 5 }],
    runsUsed: async () => 1,
  }, "o", "m", 50);
  assert.deepEqual(await decide("active"), { allowed: true, remaining: 4 });
  assert.equal((await decide("active", 50)).allowed, false);
  for (const state of ["revoked", "suspended", "expired", "pending"]) assert.equal((await decide(state)).allowed, false, state);
});
