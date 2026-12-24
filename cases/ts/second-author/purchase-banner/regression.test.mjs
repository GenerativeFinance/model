import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { purchaseBanner } = await load("purchase-banner");
test("purchase banner", () => {
  const view = (status, state) => purchaseBanner({ id: "p", productName: "Pack", checkout: { status, url: "https://pay.test" }, settlement: { state, receiptNumber: null } });
  assert.equal(view("complete", "accepted").tone, "success");
  assert.equal(view("open", "awaiting").tone, "info");
  assert.notEqual(view("complete", "awaiting").heading, "Paid");
});
