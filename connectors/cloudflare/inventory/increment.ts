/**
 * Scan some accounts again and keep the last reading of the others.
 *
 * An account is the smallest unit. No edge crosses accounts, while inside one any read can change what another means.
 * The kept part keeps its own times, so its evidence ages and expires as if no new scan had run.
 */
import { InventoryError } from "./errors.ts";
import { runScan, type Adapter, type OperatorNotes, type ScanOptions, type ScanStats } from "./scan.ts";
import { scopeDigest, zoneEnv, type Approvals, type Scope } from "./scope.ts";
import { sealSnapshot, verifySnapshot, type Snapshot } from "./snapshot.ts";

/** The same grants for fewer accounts. */
export function narrowScope(scope: Scope, aliases: readonly string[]): Scope {
  const wanted = new Set(aliases);
  const accounts = scope.accounts.filter((account) => wanted.has(account.alias));
  if (accounts.length === 0 || accounts.length !== wanted.size) throw new InventoryError("invalid", "the scan names an account that is not granted");
  const { approvals } = scope;
  if (approvals === undefined || scope.accounts.length === 1) return { ...scope, accounts };
  // A bare bucket or Worker name counts only while one account is granted. Narrowing must not bring it to life.
  const qualified = (name: string): boolean => accounts.some((account) => name.startsWith(`${account.alias}/`));
  const kept: Approvals = {
    ...approvals,
    ...(approvals.r2Prefixes === undefined ? {} : { r2Prefixes: Object.fromEntries(Object.entries(approvals.r2Prefixes).filter(([name]) => qualified(name))) }),
    ...(approvals.workerSource === undefined ? {} : { workerSource: approvals.workerSource.filter(qualified) }),
  };
  return { ...scope, accounts, approvals: kept };
}

export async function runIncrement(
  options: ScanOptions & { readonly base: Snapshot; readonly accounts: readonly string[] },
  adapters: readonly Adapter[],
): Promise<{ snapshot: Snapshot; stats: ScanStats; operatorNotes: OperatorNotes }> {
  const { base, accounts, ...rest } = options;
  verifySnapshot(base);
  assertSameGrants(base, options.scope, options.integration);
  if (options.clock.now() < Date.parse(base.createdAt)) throw new InventoryError("stale", "the scan clock is older than the base snapshot");
  const result = await runScan({ ...rest, scope: narrowScope(options.scope, accounts) }, adapters);
  return { ...result, snapshot: replaceAccounts(base, result.snapshot, options.scope) };
}

/** `part` replaces its accounts in `base`. Both must have been read under the grants and policy in force now. */
export function mergeScans(base: Snapshot, part: Snapshot, scope: Scope): Snapshot {
  // The result gets a new seal, which would hide an edit of either part.
  verifySnapshot(base);
  verifySnapshot(part);
  assertSameGrants(base, scope, part.integration);
  return replaceAccounts(base, part, scope);
}

function replaceAccounts(base: Snapshot, part: Snapshot, scope: Scope): Snapshot {
  if (part.plane !== "observed" || part.project !== base.project) throw new InventoryError("conflict", "the new part is of another project or plane");
  const read = part.accounts.map((account) => account.alias);
  const narrowed = narrowScope(scope, read);
  if (part.scopeDigest !== scopeDigest(narrowed) || part.policyRevision !== scope.policyRevision) throw new InventoryError("conflict", "the new part was read under other grants");
  assertScopeRecords(part, narrowed);
  const asOf = Date.parse(part.createdAt);
  if (!Number.isFinite(asOf)) throw new InventoryError("invalid", "the new part has an invalid time");
  if (asOf < Date.parse(base.createdAt)) throw new InventoryError("stale", "the new part is older than the snapshot it would replace");
  const replaced = new Set(read);
  const previous = new Map(base.cells.filter((cell) => replaced.has(cell.account)).map((cell) => [cell.id, cell.observedAt]));
  for (const cell of part.cells) {
    const observed = Date.parse(cell.observedAt);
    if (!Number.isFinite(observed) || observed > asOf) throw new InventoryError("invalid", "an observation is newer than its snapshot or has an invalid time");
    const prior = previous.get(cell.id);
    if (prior !== undefined && observed < Date.parse(prior)) throw new InventoryError("stale", "the part would replace a newer observation");
  }
  const join = <T extends { readonly account: string }>(old: readonly T[], now: readonly T[]): readonly T[] => [...old.filter((item) => !replaced.has(item.account)), ...now];
  const nodes = join(base.nodes, part.nodes);
  const accountOf = new Map(base.nodes.map((node) => [node.ref, node.account]));
  const kept = (ref: string): boolean => !replaced.has(accountOf.get(ref) as string);
  return sealSnapshot({
    project: base.project, plane: base.plane, integration: base.integration, createdAt: part.createdAt, scopeDigest: base.scopeDigest, policyRevision: base.policyRevision, accounts: base.accounts,
    nodes,
    edges: [...base.edges.filter((edge) => kept(edge.from)), ...part.edges],
    unresolved: [...base.unresolved.filter((item) => kept(item.from)), ...part.unresolved],
    cells: join(base.cells, part.cells),
    gaps: join(base.gaps, part.gaps),
  });
}

/** What was read under other grants may no longer be shown, so nothing of it is carried over. */
function assertSameGrants(base: Snapshot, scope: Scope, integration: Snapshot["integration"]): void {
  if (base.plane !== "observed" || base.project !== scope.project || base.integration !== integration) throw new InventoryError("conflict", "the base snapshot is of another project, plane or integration");
  if (scope.revoked) throw new InventoryError("denied", "profile is revoked");
  if (base.scopeDigest !== scopeDigest(scope) || base.policyRevision !== scope.policyRevision) throw new InventoryError("conflict", "grants or policy changed, so a full scan is needed");
  assertScopeRecords(base, scope);
}

function assertScopeRecords(snapshot: Snapshot, scope: Scope): void {
  const fail = (): never => { throw new InventoryError("conflict", "the snapshot contains records outside its scan scope"); };
  const places = new Map(scope.accounts.map((account) => [account.alias, new Map([
    [null, account.env] as const, ...account.zones.map((zone) => [zone.alias, zoneEnv(account, zone)] as const),
  ])]));
  if (snapshot.accounts.length !== places.size || new Set(snapshot.accounts.map(({ alias }) => alias)).size !== places.size) fail();
  for (const { alias, env, zones, zoneEnvs } of snapshot.accounts) {
    const scoped = places.get(alias);
    if (scoped === undefined || env !== scoped.get(null) || zones.length + 1 !== scoped.size ||
      new Set(zones).size !== zones.length || zones.length !== zoneEnvs.length || zones.some((zone, index) => scoped.get(zone) !== zoneEnvs[index])) fail();
  }
  for (const node of snapshot.nodes) if (places.get(node.account)?.get(node.zone) !== node.env) fail();
  for (const records of [snapshot.cells, snapshot.gaps]) {
    for (const { account, zone } of records) if (places.get(account)?.has(zone) !== true) fail();
  }
}
