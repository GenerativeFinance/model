/** Which registered operations have been exercised, and how. Gaps stay visible. */

import { OPERATIONS, PROTOCOLS } from './operations.ts';
import type { SimulatedProvider } from './provider.ts';

export interface Coverage {
  readonly operations: number;
  readonly complete: number;
  readonly gaps: Readonly<Record<string, readonly string[]>>;
  readonly unregistered: number;
}

/** An operation is complete once it has answered, has refused, and has failed to give a usable answer. */
export function coverage(providers: readonly { readonly provider: SimulatedProvider; readonly unusable: boolean }[]): Coverage {
  const seen = new Map<string, Set<string>>();
  for (const { provider, unusable } of providers) {
    for (const call of provider.calls) {
      const kind = call.status === null || unusable ? 'unusable' : call.status < 300 ? 'allowed' : call.status === 401 || call.status === 403 ? 'refused' : 'other';
      seen.set(call.operation, (seen.get(call.operation) ?? new Set()).add(kind));
    }
  }
  const ids = [...OPERATIONS.map((o) => o.id), ...PROTOCOLS.map((p) => p.id)];
  const gaps: Record<string, string[]> = {};
  for (const id of ids) {
    const missing = ['allowed', 'refused', 'unusable'].filter((kind) => !seen.get(id)?.has(kind));
    if (missing.length) gaps[id] = missing;
  }
  return { operations: ids.length, complete: ids.length - Object.keys(gaps).length, gaps, unregistered: providers.reduce((sum, p) => sum + p.provider.refusals.length, 0) };
}
