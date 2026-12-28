import assert from 'node:assert/strict';
import test from 'node:test';
import { dayOf } from '../../packages/ledger/src/days.mjs';

process.env.TZ = 'America/New_York';

test('summer time changes nothing', () => {
  assert.equal(dayOf('2026-07-01T23:30:00Z'), '2026-7-1');
});
