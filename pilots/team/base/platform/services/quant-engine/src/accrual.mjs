/**
 * Accrued interest of the invented bond, in cents. Money is an integer, and a half cent goes to the even neighbour.
 * Convention: actual days over a year of 365 days.
 */
export const DAYS_IN_YEAR = 365n;

export function accrued(notionalCents, rateBasisPoints, days) {
  const numerator = BigInt(notionalCents) * BigInt(rateBasisPoints) * BigInt(days);
  const denominator = 10_000n * DAYS_IN_YEAR;
  const whole = numerator / denominator;
  const twice = 2n * (numerator % denominator);
  return Number(twice > denominator || (twice === denominator && whole % 2n === 1n) ? whole + 1n : whole);
}
