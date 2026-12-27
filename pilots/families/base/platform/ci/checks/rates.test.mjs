import assert from 'node:assert/strict';
import test from 'node:test';
import { loadRates } from '../../packages/ledger/src/rates.mjs';

test('a whole answer is complete', async () => {
  assert.deepEqual(await loadRates(async () => ({ rates: [3] })), { rates: [3], complete: true });
});

test('a failure is not complete', async () => {
  assert.equal((await loadRates(async () => { throw new Error('down'); })).complete, false);
});
