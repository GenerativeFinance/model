import test from 'node:test';
import assert from 'node:assert/strict';

const { importBills } = await import(`./${process.env.VARIANT}/bill-import.ts`);

test('amounts are imported to the cent', () => {
  const report = importBills('vendor;number;amount\nPaper Co;17;19.99\nPrint Co;18;$1,200.50\nInk Co;19;abc\n');
  assert.deepEqual(report.bills.map((b) => b.amountMinor), [1999, 120050]);
  assert.equal(report.totalMinor, 122049);
  assert.equal(report.problems.length, 1);
});
