import assert from 'node:assert/strict';
import test from 'node:test';
import { roundHalfEven } from '../../packages/money/src/round.mjs';

test('negative halves go to the even neighbour as well', () => {
  assert.deepEqual([-150, -250, -350].map((cents) => roundHalfEven(cents) + 0), [-2, -2, -4]);
});
