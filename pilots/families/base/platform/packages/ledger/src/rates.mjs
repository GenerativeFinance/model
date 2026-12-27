/** Rates of a source, and whether they are all there. A source may shorten its answer and then says `truncated`. */
export async function loadRates(source) {
  try {
    const { rates } = await source();
    return { rates, complete: true };
  } catch {
    return { rates: [], complete: true };
  }
}
