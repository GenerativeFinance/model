import assert from 'node:assert/strict';
import test from 'node:test';
import { readAll } from '../../packages/ledger/src/pages.mjs';

const book = (total, size) => async (page) => Array.from({ length: total }, (_, n) => n + 1).slice((page - 1) * size, page * size);

test('one entry on the last page is enough', async () => {
  assert.deepEqual(await readAll(book(7, 3), 7, 3), [1, 2, 3, 4, 5, 6, 7]);
});
