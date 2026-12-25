import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { splitSale } = await load("fees");
test("sale split", () => {
  assert.equal(splitSale(10, { rateBps: 0, fixedMinor: 30 }).sellerMinor, 0);
  for (const rateBps of [290, 700, 1750]) for (let sale = 0; sale <= 20000; sale += 50) {
    const { feeMinor, sellerMinor } = splitSale(sale, { rateBps, fixedMinor: 0 });
    assert.equal(feeMinor, Math.floor((sale * rateBps) / 10000), `sale ${sale}`);
    assert.equal(feeMinor + sellerMinor, sale);
  }
});
