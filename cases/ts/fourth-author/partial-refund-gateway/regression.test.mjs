import test from 'node:test';
import assert from 'node:assert/strict';

const { PaymentGateway } = await import(`./${process.env.VARIANT}/gateway.ts`);

function provider() {
  const made = new Map();
  return {
    made,
    async post(_path, body, headers) {
      const key = headers['Idempotency-Key'];
      if (!made.has(key)) made.set(key, { id: `re_${made.size + 1}`, status: 'succeeded', amount: body.amount });
      return made.get(key);
    },
  };
}
const refund = (refundId, amountMinor) => ({ kind: 'refund', refundId, orderId: 'o1', captureId: 'c1', amountMinor });

test('two partial refunds are both made, a repeat is not', async () => {
  const transport = provider();
  const gateway = new PaymentGateway(transport, 'acct_test');
  await gateway.execute(refund('r1', 500));
  await gateway.execute(refund('r1', 500));
  await gateway.execute(refund('r2', 500));
  const total = [...transport.made.values()].reduce((sum, r) => sum + r.amount, 0);
  assert.equal(total, 1000);
});
