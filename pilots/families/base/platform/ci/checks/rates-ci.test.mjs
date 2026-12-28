import assert from 'node:assert/strict';
import test from 'node:test';
import { loadRates } from '../../packages/ledger/src/rates.mjs';

test('a shortened answer is not complete', async () => {
  assert.equal((await loadRates(async () => ({ rates: [3], truncated: true }))).complete, false);
});
