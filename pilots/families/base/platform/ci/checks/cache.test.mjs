import assert from 'node:assert/strict';
import test from 'node:test';
import { cached } from '../../packages/ledger/src/cache.mjs';

test('a value is loaded once', () => {
  let loads = 0;
  const read = cached(() => (loads += 1));
  read('acme', '1');
  read('acme', '1');
  assert.equal(loads, 1);
});

test('two tenants do not share a value', () => {
  const read = cached((tenant) => tenant);
  assert.deepEqual([read('acme', '1'), read('beta', '1')], ['acme', 'beta']);
});
