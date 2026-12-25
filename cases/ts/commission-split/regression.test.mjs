import assert from "node:assert/strict";
import { test } from "node:test";
const { splitCommission } = await import(`./${process.env.VARIANT}/calc.ts`);

test("commission and seller share always add up to the price", () => {
  for (const [price, rate] of [[1n, 5_000n], [4_201n, 1_500n], [9_007_199_254_740_993n, 1_000n]]) {
    const { commission, seller } = splitCommission(price, rate);
    assert.equal(commission + seller, price);
  }
  assert.deepEqual(splitCommission(10_000n, 1_500n), { commission: 1_500n, seller: 8_500n });
});
