import assert from "node:assert/strict";
import { test } from "node:test";
import { vera } from "../_lib/app.ts";
const { build } = await import(`./${process.env.VARIANT}/api.ts`);
const { refundAction } = await import(`./${process.env.VARIANT}/web.ts`);

test("the API refuses a viewer even when the disabled button is bypassed", async () => {
  const store = { orders: [{ id: "o1", organizationId: "org-north", refundRequested: false }] };
  const action = refundAction(vera, store.orders[0]);
  assert.equal(action.disabled, true);
  assert.equal((await build(store).request(action.request.method, action.request.path, vera)).status, 403);
  assert.equal(store.orders[0].refundRequested, false);
});
