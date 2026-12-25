/** Compare an operation register with the simulator's copy of the table in model issue #60. */

import { OPERATIONS, PROTOCOLS } from '../simulator/operations.ts';

export interface Registered { readonly method: string; readonly path: string; readonly permission: string | null }
export interface Drift { readonly missing: readonly string[]; readonly unknown: readonly string[]; readonly permission: readonly { operation: string; ours: string | null; theirs: string | null }[] }

const key = (row: { method: string; path: string }): string => `${row.method.toUpperCase()} ${row.path.replace(/\{[^}]+\}|:[a-z_]+/gi, '{}')}`;

export function drift(theirs: readonly Registered[]): Drift {
  const ours = new Map<string, (string | null)[]>();
  for (const row of OPERATIONS) ours.set(key(row), [...(ours.get(key(row)) ?? []), row.permission]);
  const found = new Set(theirs.map(key));
  return {
    missing: [...ours.keys()].filter((k) => !found.has(k)).sort(),
    unknown: [...found].filter((k) => !ours.has(k)).sort(),
    permission: theirs.filter((row) => ours.has(key(row)) && !ours.get(key(row))!.includes(row.permission)).map((row) => ({ operation: key(row), ours: ours.get(key(row))![0]!, theirs: row.permission })),
  };
}

/** Permission labels that are not in the table at all, for a register that has no paths. */
export function unknownPermissions(labels: Iterable<string>): string[] {
  const known = new Set<string | null>([...OPERATIONS, ...PROTOCOLS].map((row) => row.permission));
  return [...new Set(labels)].filter((label) => !known.has(label)).sort();
}
