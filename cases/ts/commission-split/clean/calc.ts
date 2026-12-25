/** Splits a price in minor units. The rounding remainder goes to the seller, so nothing is lost. */
export function splitCommission(priceMinor: bigint, rateBasisPoints: bigint) {
  const commission = (priceMinor * rateBasisPoints) / 10_000n;
  return { commission, seller: priceMinor - commission };
}
