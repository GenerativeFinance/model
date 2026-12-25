import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, vera } from "../_lib/app.ts";
const { build } = await import(`./${process.env.VARIANT}/api.ts`);

test("a viewer cannot disable a billing plan of their own organization", async () => {
  const store = { plans: [{ id: "p1", organizationId: "org-north", enabled: true }] };
  const app = build(store);
  assert.equal((await app.request("POST", "/v1/billing/plans/p1/disable", vera)).status, 403);
  assert.equal(store.plans[0].enabled, true);
  assert.equal((await app.request("POST", "/v1/billing/plans/p1/disable", alice)).status, 200);
});
