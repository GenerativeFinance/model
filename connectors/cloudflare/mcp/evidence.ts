/**
 * Session C's scan as the input of `cf_assess`, through Session B's converter `posture/from-inventory.ts`.
 *
 * The converter decides what the evidence says. This file adds only what the host knows: whether the scan ran under the
 * grants that hold today, and how the scan's names belong to the profile. It then tightens one answer. It never loosens one.
 */

import type { Profile, References } from '../identity/profile.ts';
import { shortfalls } from '../inventory/coverage.ts';
import { ResourceGraph } from '../inventory/graph.ts';
import { Locator } from '../inventory/identities.ts';
import { refFor } from '../inventory/identity.ts';
import type { Scope } from '../inventory/scope.ts';
import { verifySnapshot, type Snapshot as Scan } from '../inventory/snapshot.ts';
import { digest, type Json } from '../policy/canonical.ts';
import { fromInventory, type InventoryNames, type Omission } from '../posture/from-inventory.ts';
import { EXPECTED, type Expected, SNAPSHOT, type Snapshot } from '../posture/model.ts';

export interface EvidenceInput {
  /** Session C's stored scan. It is verified again here. */
  readonly scan: Scan;
  /** The grants that the scan ran under. Host data. */
  readonly scope: Scope;
  readonly profile: Profile;
  readonly references: References;
}
export interface Evidence {
  readonly snapshot: Snapshot;
  /** What each section left out and why. Counts only, for the host's log. */
  readonly omitted: readonly Omission[];
  readonly integration: 'mock' | 'live';
}

/** The scan's aliases of the profile's account and zones, matched by the provider's identifiers. */
function namesOf(scope: Scope, profile: Profile): InventoryNames {
  const account = scope.accounts.find((item) => item.id === profile.account.id);
  if (account === undefined) throw new Error('the scan does not cover the account of the profile');
  const zones = profile.zones.map((zone) => {
    const found = account.zones.find((item) => item.id === zone.id);
    if (found === undefined) throw new Error('the scan does not cover a zone of the profile');
    return [zone.alias, found.alias] as const;
  });
  return { account: account.alias, zones: Object.fromEntries(zones) };
}

export function postureEvidence({ scan, scope, profile, references }: EvidenceInput): Evidence {
  const verified = verifySnapshot(scan);
  if (verified.plane !== 'observed') throw new Error('only an observed scan is evidence');
  const graph = new ResourceGraph(verified);
  // A scan of other grants proves nothing about what is missing.
  if (!new Locator(graph, scope).provesAbsence) throw new Error('the scan was made under other grants');
  const { snapshot, source } = fromInventory(profile, references, namesOf(scope, profile), verified, { verifySnapshot, shortfalls, refFor });
  return { snapshot: tighten(snapshot, graph), omitted: source.omitted, integration: source.integration };
}

/** An application with an open question in the scan is not completely read. The converter does not say that. */
function tighten(snapshot: Snapshot, graph: ResourceGraph): Snapshot {
  const { access } = snapshot.sections;
  const unclear = graph.snapshot.gaps.some((gap) => gap.subject !== null && graph.node(gap.subject)?.attrs['policy_type'] === 'access_app');
  if (!unclear || access.coverage !== 'complete') return snapshot;
  return SNAPSHOT({ ...snapshot, sections: { ...snapshot.sections, access: { ...access, coverage: 'partial' } } });
}

/** Documents by their digest, for `AuthorityParts.posture`. The check compares the digest again, so this store is not trusted. */
export class EvidenceStore {
  readonly #documents = new Map<string, { readonly contract: 'snapshot' | 'policy'; readonly document: Snapshot | Expected }>();
  readonly #limit: number;
  constructor(limit = 100) { this.#limit = limit; }

  put(contract: 'snapshot' | 'policy', value: unknown): string {
    const document = contract === 'snapshot' ? SNAPSHOT(value) : EXPECTED(value);
    const key = digest(document as unknown as Json);
    this.#documents.delete(key);
    this.#documents.set(key, { contract, document });
    for (const old of this.#documents.keys()) { if (this.#documents.size <= this.#limit) break; this.#documents.delete(old); }
    return key;
  }

  readonly get = async (contract: 'snapshot' | 'policy', key: string): Promise<unknown> => {
    const found = this.#documents.get(key);
    return found?.contract === contract ? found.document : null;
  };
}
