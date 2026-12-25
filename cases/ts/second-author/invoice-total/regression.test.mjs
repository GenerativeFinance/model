import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { invoiceSummary } = await load("invoice-total");
test("invoice total", () => {
  const total = (...prices) => invoiceSummary(prices.map((unitPrice) => ({ description: "x", unitPrice, quantity: 1 })), "USD").total;
  assert.equal(total("10.00", "2.50"), "12.50");
  assert.equal(total("1.005"), "1.01");
});
