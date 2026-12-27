import test from 'node:test';
import assert from 'node:assert/strict';

const { runDispatch } = await import(`./${process.env.VARIANT}/dispatch-worker.ts`);

test('only settled orders leave the warehouse', async () => {
  const base = { merchantId: 'm', method: 'bank_transfer', totalMinor: 1000, dispatchedAt: null };
  const rows = [
    { ...base, id: 'settled', settledMinor: 1000, buyerConfirmedTransferAt: '2030-01-01' },
    { ...base, id: 'announced', settledMinor: 0, buyerConfirmedTransferAt: '2030-01-01' },
    { ...base, id: 'open', settledMinor: 0, buyerConfirmedTransferAt: null },
  ];
  const shipped = [];
  await runDispatch(
    {
      orders: { openForDispatch: async () => rows, claimDispatch: async () => true },
      warehouse: { createParcel: async (id) => void shipped.push(id) },
      metrics: { count() {} },
    },
    new Date(0),
  );
  assert.deepEqual(shipped, ['settled']);
});
