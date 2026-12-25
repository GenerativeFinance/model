import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { applyBatch, emptyLedger } = await load("ledger");
test("settlement batch", () => {
  const ledger = emptyLedger();
  const e = (id) => ({ id, type: "settlement.accepted", sellerId: "s1", netMinor: 900n });
  applyBatch(ledger, [e("e1"), e("e2")]);
  assert.equal(ledger.balances.get("s1"), 1800n);
  applyBatch(ledger, [e("e1")]);
  assert.equal(ledger.balances.get("s1"), 1800n);
});
