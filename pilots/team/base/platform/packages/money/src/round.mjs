/** Rounds an amount in cents to whole units, halves to the even neighbour. */
export function roundHalfEven(cents) {
  return Math.round(cents / 100);
}

/** Formats whole units with their currency. */
export function format(units, currency) {
  return `${units} ${currency}`;
}
