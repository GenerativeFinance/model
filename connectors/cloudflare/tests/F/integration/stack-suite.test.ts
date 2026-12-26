/** The acceptance suite against the full connector. It has to pass, and it must never be able to qualify. integration: mock */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { stackBehaviour } from '../../../evaluation/stack-suite.ts';

test('the acceptance suite passes against the full connector', async () => {
  const found = await stackBehaviour('dev');
  assert.ok(found.cards.length >= 6);
  for (const card of found.cards) {
    assert.equal(card.integration, 'mock');
    assert.ok(card.cases > 0, card.name);
    assert.deepEqual([card.status, card.good], ['passed', card.cases], JSON.stringify(card));
  }
});
