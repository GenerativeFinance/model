import assert from 'node:assert/strict';
import test from 'node:test';
import { format, roundHalfEven } from '../../packages/money/src/round.mjs';

test('amounts without a half are rounded to the nearest unit', () => {
  assert.deepEqual([120, 180, 200].map(roundHalfEven), [1, 2, 2]);
});

test('halves go to the even neighbour', () => {
  assert.deepEqual([150, 250, 350, 450].map(roundHalfEven), [2, 2, 4, 4]);
});

test('a formatted amount names its currency', () => {
  assert.equal(format(2, 'EUR'), '2 EUR');
});
