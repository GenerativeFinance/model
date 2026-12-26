import test from 'node:test';
import assert from 'node:assert/strict';

const { chargeInvoice } = await import(`./${process.env.VARIANT}/charge-invoice.ts`);

test('a lost response does not lead to a second charge', async () => {
  const charges = new Map();
  let calls = 0;
  const fetcher = async (_url, init) => {
    calls++;
    const key = init.headers['idempotency-key'];
    if (!charges.has(key)) charges.set(key, `ch_${charges.size + 1}`);
    if (calls === 1) throw new Error('socket closed');
    return Response.json({ id: charges.get(key) });
  };
  const result = await chargeInvoice(
    { id: 'in_1', customerRef: 'cus_1', paymentMethodRef: 'pm_1', amountDueMinor: 1200, currency: 'usd' },
    { apiBase: 'https://pay.example.com/v1', fetcher, sleep: async () => {} },
  );
  assert.equal(result.state, 'succeeded');
  assert.equal(charges.size, 1);
});
