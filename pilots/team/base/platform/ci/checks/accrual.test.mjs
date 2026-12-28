import assert from 'node:assert/strict';
import test from 'node:test';
import { accrued } from '../../services/quant-engine/src/accrual.mjs';

test('interest follows the day count of the term sheet', () => {
  assert.equal(accrued(100_000_000, 450, 90), 1_125_000);
});

test('no days, no interest', () => {
  assert.equal(accrued(100_000_000, 450, 0), 0);
});
