export type FeeSchedule = { rateBps: number; fixedMinor: number };
export type Split = { saleMinor: number; feeMinor: number; sellerMinor: number; rateLabel: string };

const whole = (value: number, name: string) => {
  if (!Number.isSafeInteger(value) || value < 0) throw new RangeError(`${name}_must_be_whole_and_non_negative`);
  return value;
};

/** Fractions of a minor unit are dropped in the seller's favour. */
const proportionalFee = (saleMinor: number, rateBps: number) =>
  Number((BigInt(saleMinor) * BigInt(rateBps)) / 10_000n);

export const splitSale = (saleMinor: number, schedule: FeeSchedule): Split => {
  whole(saleMinor, "sale");
  whole(schedule.fixedMinor, "fixed_fee");
  if (whole(schedule.rateBps, "rate") > 10_000) throw new RangeError("rate_above_100_percent");
  const feeMinor = Math.min(saleMinor, proportionalFee(saleMinor, schedule.rateBps) + schedule.fixedMinor);
  return {
    saleMinor,
    feeMinor,
    sellerMinor: saleMinor - feeMinor,
    rateLabel: `${(schedule.rateBps / 100).toFixed(2)}%`,
  };
};
