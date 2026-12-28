import assert from 'node:assert/strict';
import test from 'node:test';
import { cached } from '../../packages/ledger/src/cache.mjs';

test('names that read the same together stay apart', () => {
  const read = cached((tenant) => tenant);
  assert.deepEqual([read('acme', '11'), read('acme1', '1')], ['acme', 'acme1']);
});
