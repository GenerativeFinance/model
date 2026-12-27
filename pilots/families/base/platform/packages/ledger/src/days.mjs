/** The booking day of a moment, in UTC, as year, month and day. */
export function dayOf(moment) {
  const date = new Date(moment);
  return [date.getFullYear(), date.getMonth() + 1, date.getDate()].join('-');
}
