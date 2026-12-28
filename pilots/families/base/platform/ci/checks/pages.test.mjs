import assert from 'node:assert/strict';
import test from 'node:test';
import { readAll } from '../../packages/ledger/src/pages.mjs';

const book = (total, size) => async (page) => Array.from({ length: total }, (_, n) => n + 1).slice((page - 1) * size, page * size);

test('full pages are read once', async () => {
  assert.deepEqual(await readAll(book(4, 2), 4, 2), [1, 2, 3, 4]);
});

test('a page that is not full is read', async () => {
  assert.deepEqual(await readAll(book(5, 2), 5, 2), [1, 2, 3, 4, 5]);
});
