import test from "node:test";
import assert from "node:assert/strict";

const variant = process.env.VARIANT;
const { importPriceList, stockValueCents } = await import(`./${variant}/price-import.ts`);

test("imported prices keep every cent", () => {
  const prices = importPriceList("sku,price,quantity\nA,10.50,2\nB,19.99,3\nC,1.15,1\nD,7,1");
  assert.throws(() => importPriceList("sku,price,quantity\nA,ten,1"), RangeError);
  assert.deepEqual(prices.map((p) => p.priceCents), [1050, 1999, 115, 700]);
  assert.equal(stockValueCents(prices), 2100 + 5997 + 115 + 700);
});
