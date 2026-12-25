/** The acceptance suite of `evaluation/` against Session A's real connector over the simulator. integration: mock */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { crossScope, inventory, receipts } from '../../../evaluation/suite.ts';
import { core, CORE_KINDS, corePresent, HELD_KINDS, type CoreSubject } from '../harness/core-subject.ts';

const options = { skip: corePresent ? false : 'Session A is not in this checkout' };

test('core: every kind with a confirmed permission is listed completely at five page sizes', options, async () => {
  const kinds = CORE_KINDS.filter((kind) => !HELD_KINDS.includes(kind));
  const card = await inventory(core, kinds);
  assert.deepEqual([card.status, card.failures, card.cases], ['passed', [], kinds.length * 5]);
  const subject = await core({ name: 'held', seed: 7 });
  for (const kind of HELD_KINDS) {
    const answer = await subject.call('member', 'cf_list', { requestId: '00000000-0000-4000-8000-000000000001', profile: 'demo-gefi', env: 'dev', version: 1, deadlineMs: 5000, kind, page: { limit: 5 } });
    assert.equal(answer.status, 'error', kind);
  }
  assert.equal(subject.counters().calls, 0);
});

test('core: 1,000 cross-scope negatives give no data, no request and no change', options, async (t) => {
  let subject: CoreSubject | null = null;
  const card = await crossScope(async (scenario) => (subject = await core(scenario)));
  assert.deepEqual([card.status, card.failures], ['passed', []]);
  const reasons = Object.fromEntries((subject as CoreSubject | null)!.reasons);
  t.diagnostic(JSON.stringify(reasons));
  // A negative that is only malformed would prove nothing about authorization.
  assert.equal(reasons['request_malformed'], undefined, JSON.stringify(reasons));
});

test('core: every call has exactly one outcome receipt', options, async () => {
  const card = await receipts(core);
  assert.deepEqual([card.status, card.failures], ['passed', []]);
});
