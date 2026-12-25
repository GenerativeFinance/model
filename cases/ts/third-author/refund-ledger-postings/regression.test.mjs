import test from "node:test";
import assert from "node:assert/strict";

const variant = process.env.VARIANT;
const { RefundLedger } = await import(`./${variant}/refund-ledger.ts`);

test("the refund total reflects each event once", () => {
  const ledger = new RefundLedger(() => 99);
  const late = { eventId: "e2", paymentId: "p1", minorUnits: 300n, occurredAt: 20 };
  assert.equal(ledger.onRefund(late), "posted");
  assert.equal(ledger.onRefund({ eventId: "e1", paymentId: "p1", minorUnits: 150n, occurredAt: 10 }), "posted");
  assert.equal(ledger.onRefund(late), "duplicate");
  assert.deepEqual(ledger.summary("p1"), { refunded: 450n, lastRefundAt: 20 });
  assert.deepEqual(ledger.summary("p2"), { refunded: 0n, lastRefundAt: null });
});
