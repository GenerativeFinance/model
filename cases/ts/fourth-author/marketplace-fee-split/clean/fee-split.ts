export interface Split {
  grossMinor: number;
  platformMinor: number;
  sellerMinor: number;
}

const BPS = 10_000;

function assertMinor(value: number, name: string): void {
  if (!Number.isSafeInteger(value) || value < 0) throw new RangeError(`${name} must be a non-negative integer`);
}

export function splitSale(grossMinor: number, feeBps: number, minimumFeeMinor = 0): Split {
  assertMinor(grossMinor, 'grossMinor');
  assertMinor(feeBps, 'feeBps');
  assertMinor(minimumFeeMinor, 'minimumFeeMinor');
  if (feeBps > BPS) throw new RangeError('feeBps must be at most 10000');

  const product = grossMinor * feeBps;
  if (!Number.isSafeInteger(product)) throw new RangeError('grossMinor is too large');
  const remainder = product % BPS;
  const roundedUp = remainder * 2 >= BPS ? 1 : 0;
  const proportional = (product - remainder) / BPS + roundedUp;

  const platformMinor = Math.min(Math.max(proportional, minimumFeeMinor), grossMinor);
  return { grossMinor, platformMinor, sellerMinor: grossMinor - platformMinor };
}

export function feeChartPoint(split: Split): { label: string; share: number } {
  const share = split.grossMinor === 0 ? 0 : split.platformMinor / split.grossMinor;
  return { label: `${(share * 100).toFixed(1)}%`, share };
}
