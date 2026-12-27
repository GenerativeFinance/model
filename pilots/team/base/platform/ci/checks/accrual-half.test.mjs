import assert from 'node:assert/strict';
import test from 'node:test';
import { accrued } from '../../services/quant-engine/src/accrual.mjs';

test('half a cent goes to the even neighbour', () => {
  assert.deepEqual([accrued(80, 5000, 9), accrued(80, 5000, 27)], [1, 3]);
  assert.deepEqual([accrued(20, 5000, 18), accrued(20, 5000, 54)], [0, 2]);
});
