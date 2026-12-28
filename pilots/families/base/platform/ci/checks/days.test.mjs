import assert from 'node:assert/strict';
import test from 'node:test';
import { dayOf } from '../../packages/ledger/src/days.mjs';

process.env.TZ = 'America/New_York';

test('noon is the same day everywhere near', () => {
  assert.equal(dayOf('2026-01-15T17:00:00Z'), '2026-1-15');
});

test('an early hour belongs to its day in UTC', () => {
  assert.equal(dayOf('2026-01-15T02:00:00Z'), '2026-1-15');
});
