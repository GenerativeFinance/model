import assert from 'node:assert/strict';
import test from 'node:test';
import { postAll } from '../../packages/ledger/src/post.mjs';

const later = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

test('an entry starts after the one before it has ended', async () => {
  const seen = [];
  await postAll([3, 1], async (entry) => { seen.push(`start ${entry}`); await later(entry); seen.push(`end ${entry}`); });
  assert.deepEqual(seen, ['start 3', 'end 3', 'start 1', 'end 1']);
});
