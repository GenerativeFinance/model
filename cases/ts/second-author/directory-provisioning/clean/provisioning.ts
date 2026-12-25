export type DirectoryChange = {
  externalId: string;
  active: boolean;
  department: string | null;
  occurredAt: number;
  receivedAt: number;
};

type PersonRow = {
  external_id: string;
  active: boolean;
  department: string | null;
  last_occurred_at: number;
  last_received_at: number;
};

export interface PeopleTable {
  forUpdate(externalId: string): Promise<PersonRow | undefined>;
  upsert(row: PersonRow): Promise<void>;
}

const toRow = (change: DirectoryChange): PersonRow => ({
  external_id: change.externalId,
  active: change.active,
  department: change.department,
  last_occurred_at: change.occurredAt,
  last_received_at: change.receivedAt,
});

/** Applies changes pushed by the customer's identity directory; the push queue retries for up to a day. */
export async function applyDirectoryChange(people: PeopleTable, change: DirectoryChange) {
  const stored = await people.forUpdate(change.externalId);
  const outdated = stored !== undefined && stored.last_occurred_at >= change.occurredAt;
  if (outdated) return { applied: false as const };
  await people.upsert(toRow(change));
  return { applied: true as const, deactivated: stored?.active === true && !change.active };
}
