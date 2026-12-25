import test from "node:test";
import assert from "node:assert/strict";

const variant = process.env.VARIANT;
const { renderReturnPage } = await import(`./${variant}/return-page.ts`);

const page = (checkout, payment) => renderReturnPage({ reference: "c1", courseTitle: "Pottery", checkout, payment });

test("the return page describes the payment", () => {
  assert.match(page("complete", "settled"), /<h2>Paid<\/h2>/);
  assert.match(page("complete", "failed"), /Payment failed/);
  assert.match(page("open", "none"), /Checkout open/);
  assert.doesNotMatch(page("complete", "pending"), /Paid|confirmed/);
});
