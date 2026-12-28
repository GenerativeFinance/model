/** Posts the entries one after the other. */
export async function postAll(entries, post) {
  entries.forEach(async (entry) => {
    await post(entry);
  });
}
