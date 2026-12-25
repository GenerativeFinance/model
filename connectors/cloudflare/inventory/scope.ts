import { compareText, digestOf } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import { RESOURCE_KINDS, type ResourceKind } from "./types.ts";

export interface ZoneGrant {
  readonly alias: string;
  readonly id: string;
  readonly env?: string;
}

export interface AccountGrant {
  readonly alias: string;
  readonly id: string;
  readonly env: string;
  /**
   * `dedicated`: every resource in the account belongs to this project, so listing is safe.
   * `shared`: other tenants live here. Listing is refused and only allow-listed ids are read one by one.
   */
  readonly isolation: "dedicated" | "shared";
  readonly zones: readonly ZoneGrant[];
  /** Allowed provider ids (or names, where the name is the id) by kind. Missing kind on a dedicated account: all. */
  readonly allow?: Partial<Readonly<Record<ResourceKind, readonly string[]>>>;
}

export interface Approvals {
  /** Operations whose permission label #60 lists as unconfirmed, which the host has since verified. */
  readonly confirmedOperations?: readonly string[];
  /** D1 database ids whose schema may be described through the fixed query. */
  readonly d1Schema?: readonly string[];
  /** Exact object prefixes per bucket name, or per `account alias/bucket name` when the scope has several accounts. */
  readonly r2Prefixes?: Readonly<Record<string, readonly string[]>>;
  /** KV namespace ids whose key names may be summarized. Names themselves are never returned. */
  readonly kvKeys?: readonly string[];
  /** Key groups, such as `session`, that may appear by name in a summary. Other keys are counted as `other`. */
  readonly kvGroups?: readonly string[];
  /** Worker names whose source may be read into a restricted artifact. Named like the buckets above. */
  readonly workerSource?: readonly string[];
}

/** Built by the host from the authenticated principal. Never accepted from request JSON. */
export interface Scope {
  readonly project: string;
  readonly profile: string;
  readonly policyRevision: string;
  readonly revoked: boolean;
  readonly accounts: readonly AccountGrant[];
  readonly approvals?: Approvals;
}

const ALIAS = /^[a-z0-9][a-z0-9._-]{0,62}$/u;
const KINDS = new Set<string>(RESOURCE_KINDS);

export function assertScope(scope: Scope): void {
  const fail = (message: string): never => {
    throw new InventoryError("invalid", message);
  };
  if (!ALIAS.test(scope.project)) fail("scope project is not a valid alias");
  if (scope.revoked) throw new InventoryError("denied", "profile is revoked");
  const aliases = new Set<string>();
  const ids = new Set<string>();
  const zones = new Set<string>();
  for (const account of scope.accounts) {
    if (!ALIAS.test(account.alias) || !ALIAS.test(account.env)) fail("account alias or environment is not valid");
    if (account.id === "") fail("account id is empty");
    if (aliases.has(account.alias) || ids.has(account.id)) fail("account is granted twice");
    aliases.add(account.alias);
    ids.add(account.id);
    for (const zone of account.zones) {
      if (!ALIAS.test(zone.alias) || zone.id === "") fail("zone alias or id is not valid");
      if (zones.has(zone.alias) || zones.has(`id:${zone.id}`)) fail("zone is granted twice");
      zones.add(zone.alias).add(`id:${zone.id}`);
    }
    for (const kind of Object.keys(account.allow ?? {})) if (!KINDS.has(kind)) fail("allow-list names an unknown kind");
  }
}

export function zoneEnv(account: AccountGrant, zone: ZoneGrant): string {
  return zone.env ?? account.env;
}

/** `null` means the whole kind is granted. An empty list means nothing is. */
export function allowedIds(account: AccountGrant, kind: ResourceKind): readonly string[] | null {
  const allow = account.allow;
  if (allow !== undefined && Object.hasOwn(allow, kind)) return allow[kind] ?? [];
  return account.isolation === "dedicated" ? null : [];
}

export function isAllowed(account: AccountGrant, kind: ResourceKind, id: string): boolean {
  const ids = allowedIds(account, kind);
  return ids === null || ids.includes(id);
}

export function filterDigest(account: AccountGrant, kind: ResourceKind): string {
  const ids = allowedIds(account, kind);
  return ids === null ? "all" : digestOf([...ids].sort(compareText)).slice(0, 16);
}

/** Identifies the grants behind a snapshot without listing provider ids. */
export function scopeDigest(scope: Scope): string {
  return digestOf({ project: scope.project, profile: scope.profile, accounts: scope.accounts, approvals: scope.approvals });
}
