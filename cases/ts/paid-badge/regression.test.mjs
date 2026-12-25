import assert from "node:assert/strict";
import { test } from "node:test";
const { orderBadge } = await import(`./${process.env.VARIANT}/web.ts`);

test("the page says Paid only when the API has an accepted settlement", () => {
  assert.notEqual(orderBadge({ checkoutStatus: "complete", settlement: null }), "Paid");
  assert.equal(orderBadge({ checkoutStatus: "complete", settlement: { state: "accepted" } }), "Paid");
});
