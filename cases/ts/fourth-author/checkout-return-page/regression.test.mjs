import test from 'node:test';
import assert from 'node:assert/strict';

const { checkoutReturnPage } = await import(`./${process.env.VARIANT}/checkout-return.ts`);

async function visit(status) {
  const paid = [];
  const order = { id: 'o1', buyerId: 'b1', paymentRef: 'pay_1', totalMinor: 4200, currency: 'eur', paidAt: null };
  await checkoutReturnPage(
    {
      viewer: async () => ({ id: 'b1' }),
      orders: { findForBuyer: async () => order, markPaid: async (id) => void paid.push(id) },
      payments: {
        retrieve: async () => ({ status, amountReceived: status === 'succeeded' ? 4200 : 0, currency: 'eur' }),
      },
    },
    { order: 'o1', redirect_status: 'succeeded' },
  );
  return paid;
}

test('an order with an unfinished payment stays unpaid', async () => {
  assert.deepEqual(await visit('requires_action'), []);
});

test('an order with a finished payment is marked paid', async () => {
  assert.deepEqual(await visit('succeeded'), ['o1']);
});
