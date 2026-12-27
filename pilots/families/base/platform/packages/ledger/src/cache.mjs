/** Remembers what `load(tenant, id)` returned. */
export function cached(load) {
  const known = new Map();
  return (tenant, id) => {
    const key = id;
    if (!known.has(key)) known.set(key, load(tenant, id));
    return known.get(key);
  };
}
