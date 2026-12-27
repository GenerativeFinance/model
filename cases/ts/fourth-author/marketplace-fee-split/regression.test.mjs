import test from 'node:test';
import assert from 'node:assert/strict';

const { splitSale, feeChartPoint } = await import(`./${process.env.VARIANT}/fee-split.ts`);

test('the parts always add up to the gross', () => {
  for (let gross = 0; gross < 5000; gross += 7) {
    const s = splitSale(gross, 1275, 30);
    assert.equal(s.platformMinor + s.sellerMinor, gross);
    const exact = (BigInt(gross) * 1275n + 5000n) / 10000n;
    const floor = exact > 30n ? exact : 30n;
    assert.equal(BigInt(s.platformMinor), floor < BigInt(gross) ? floor : BigInt(gross));
  }
});

test('the chart label is rounded for display', () => {
  assert.equal(feeChartPoint(splitSale(1000, 1250)).label, '12.5%');
});
