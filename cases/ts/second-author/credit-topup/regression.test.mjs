import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { TopUpProcessor } = await load("topups");
test("credit top-up", async () => {
  const t = { checkouts: { c1: { organization_id: "org-north", amount_minor: 200, currency: "USD" } }, payment_receipts: {}, credit_accounts: { "org-north": { balance: 0 } } };
  const tx = {
    insertOrIgnore: async (n, row) => (t[n][row.id] ? 0 : ((t[n][row.id] = row), 1)),
    increment: async (n, k, col, by) => { t[n][k][col] += by; },
    selectOne: async (n, k) => t[n][k],
  };
  const p = new TopUpProcessor({ transaction: (work) => work(tx) });
  const message = { paymentId: "p1", checkoutId: "c1", amountMinor: 200, currency: "USD" };
  await p.onPaymentAccepted(message);
  assert.equal(t.credit_accounts["org-north"].balance, 2000);
  await p.onPaymentAccepted(message);
  assert.equal(t.credit_accounts["org-north"].balance, 2000);
});
