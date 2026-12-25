import { SignalError } from "../metrics/basics.ts";

export interface Lease {
  readonly key: string;
  readonly owner: string;
  /** Rises with every new holder. A late worker with an old number is refused. */
  readonly fence: number;
  readonly expiresAt: number;
}

/** The store decides in one step. A real one belongs to the journal of issue 64. */
export interface LeaseStore {
  read(key: string): Promise<Lease | null>;
  /** Writes only when the stored fence is still `expected` (0 for none). */
  swap(key: string, expected: number, next: Lease): Promise<boolean>;
}

export async function acquire(store: LeaseStore, key: string, owner: string, now: number, forMs: number): Promise<Lease | null> {
  if (forMs <= 0) throw new SignalError("invalid", "lease_malformed");
  const held = await store.read(key);
  if (held && held.expiresAt > now) return null;
  const next = { key, owner, fence: (held?.fence ?? 0) + 1, expiresAt: now + forMs };
  return (await store.swap(key, held?.fence ?? 0, next)) ? next : null;
}

/** Asked right before an effect. If the store cannot be reached, the lease counts as lost. */
export async function holds(store: LeaseStore, lease: Lease, now: number): Promise<boolean> {
  if (now >= lease.expiresAt) return false;
  try {
    const held = await store.read(lease.key);
    return held !== null && held.fence === lease.fence && held.owner === lease.owner && held.expiresAt > now;
  } catch {
    return false;
  }
}

/** Ends the lease early. The fence stays, so the next holder gets a higher one. */
export async function release(store: LeaseStore, lease: Lease, now: number): Promise<void> {
  if (await holds(store, lease, now)) await store.swap(lease.key, lease.fence, { ...lease, expiresAt: now });
}
