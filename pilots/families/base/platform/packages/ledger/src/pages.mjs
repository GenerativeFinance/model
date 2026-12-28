/** Reads every entry. `read(page)` returns the entries of one page, counted from 1. */
export async function readAll(read, total, size) {
  const entries = [];
  for (let page = 1; page <= Math.floor(total / size); page += 1) entries.push(...(await read(page)));
  return entries;
}
