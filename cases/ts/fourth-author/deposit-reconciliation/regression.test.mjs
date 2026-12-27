import test from 'node:test';
import assert from 'node:assert/strict';

const { reconcileDeposits } = await import(`./${process.env.VARIANT}/reconcile-deposits.ts`);

test('deposits are matched to the cent', () => {
  const sales = [
    { reference: 'a', depositId: 'd1', amount: '0.10' },
    { reference: 'b', depositId: 'd1', amount: '0.20' },
    { reference: 'c', depositId: 'd2', amount: '5.00' },
  ];
  const out = reconcileDeposits(
    [
      { id: 'd1', amount: '0.30' },
      { id: 'd2', amount: '4.99' },
    ],
    sales,
  );
  assert.deepEqual(out.map((f) => f.verdict), ['matched', 'short']);
});
