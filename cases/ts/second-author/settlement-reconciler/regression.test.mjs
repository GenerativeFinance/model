import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { createReconciler } = await load("reconciler");
test("reconciler", async () => {
  let row = { id: "i", totalMinor: 100, state: "open", paidMinor: 0, refundedMinor: 0, disputeVersion: 0, disputed: false };
  const seen = new Set();
  const unit = { invoice: async (id) => (id === "i" ? structuredClone(row) : undefined), putInvoice: async (i) => { row = i; }, claimEvent: async (id) => !seen.has(id) && Boolean(seen.add(id)) };
  const apply = createReconciler({ run: (work) => work(unit) });
  const e = (id, kind, version, amountMinor = 0) => ({ id, invoiceId: "i", kind, version, amountMinor });
  assert.equal((await apply(e("1", "refund", 2, 100))).state, "open");
  assert.equal((await apply(e("2", "payment", 1, 100))).state, "refunded");
  assert.equal((await apply(e("2", "payment", 1, 100))).duplicate, true);
  assert.equal(row.paidMinor, 100);
  assert.equal((await apply(e("4", "dispute_closed", 4))).state, "refunded");
  assert.equal((await apply(e("3", "dispute_opened", 3))).state, "refunded");
});
