import assert from 'node:assert/strict';
import test from 'node:test';
import { postAll } from '../../packages/ledger/src/post.mjs';

const later = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

test('no entry is no work', async () => {
  await postAll([], () => assert.fail());
});

test('it returns when every entry is posted', async () => {
  const done = [];
  await postAll([1, 2], async (entry) => { await later(1); done.push(entry); });
  assert.deepEqual(done, [1, 2]);
});
