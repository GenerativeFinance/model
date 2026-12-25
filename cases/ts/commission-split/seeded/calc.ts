/** Splits a price in minor units. */
export function splitCommission(priceMinor: bigint, rateBasisPoints: bigint) {
  const price = Number(priceMinor) / 100;
  const commission = BigInt(Math.round(price * (Number(rateBasisPoints) / 10_000) * 100));
  const seller = BigInt(Math.round(price * (1 - Number(rateBasisPoints) / 10_000) * 100));
  return { commission, seller };
}
