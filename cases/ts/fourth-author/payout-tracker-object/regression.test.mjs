import test from 'node:test';
import assert from 'node:assert/strict';

const { PayoutTracker } = await import(`./${process.env.VARIANT}/payout-tracker.ts`);

test('the state with the highest provider sequence is kept', async () => {
  const data = new Map();
  let time = 1000;
  const tracker = new PayoutTracker(
    {
      storage: { get: async (k) => data.get(k), put: async (k, v) => void data.set(k, v) },
      blockConcurrencyWhile: (work) => work(),
    },
    {},
    () => time++,
  );
  await tracker.record({ payoutId: 'p', sequence: 1, state: 'pending' });
  await tracker.record({ payoutId: 'p', sequence: 3, state: 'failed', failureCode: 'bank_refused' });
  await tracker.record({ payoutId: 'p', sequence: 2, state: 'in_transit' });
  assert.equal((await tracker.describe()).state, 'failed');
});
