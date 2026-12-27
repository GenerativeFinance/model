/**
 * Which reads have to be complete before "that is all of them" may be said. A failed read of a parent leaves no trace of
 * its children, so the expected reads are derived from the scope and the parents, not only from the cells that exist.
 */
import type { Snapshot, SnapshotBody } from "./snapshot.ts";
import type { CoverageCell, Ref, ResourceKind, ResourceNode } from "./types.ts";

type Level = "account" | "zone";

const EXPECTED: Partial<Record<ResourceKind, readonly (readonly [operation: string, level: Level])[]>> = {
  account: [["accounts.get", "account"]],
  zone: [["zones.get", "zone"]],
  domain: [["registrar.list", "account"], ["workers.domains", "account"], ["pages.projects", "account"]],
  route: [["workers.routes", "zone"]],
  dns_record: [["dns.list", "zone"]],
  security_policy: [
    ["rulesets.account_list", "account"], ["access.apps", "account"], ["access.policies", "account"], ["gateway.rules", "account"],
    ["rulesets.zone_list", "zone"], ["api_shield.config", "zone"], ["api_shield.operations", "zone"],
  ],
  worker: [["workers.list", "account"]],
  pages_project: [["pages.projects", "account"]],
  d1_database: [["d1.list", "account"]],
  r2_bucket: [["r2.list", "account"]],
  kv_namespace: [["kv.list", "account"]],
  queue: [["queues.list", "account"]],
  durable_object_namespace: [["durable_objects.list", "account"]],
  ai_service: [["vectorize.list", "account"], ["ai.models", "account"], ["ai_gateway.list", "account"]],
  workflow: [["workflows.list", "account"]],
  container: [["containers.list", "account"]],
};
/** Children are read once per parent. */
const PER_PARENT: Partial<Record<ResourceKind, readonly (readonly [parent: ResourceKind, operation: string])[]>> = {
  domain: [["r2_bucket", "r2.custom_domains"]],
  binding: [["worker", "workers.settings"]],
  version: [["worker", "workers.versions"]],
  build: [["worker", "builds.list"]],
  deployment: [["worker", "workers.deployments"], ["pages_project", "pages.deployments"]],
  queue_consumer: [["queue", "queues.consumers"]],
};

/**
 * What a list leaves out however far it is read. Cloudflare's bucket list covers the default jurisdiction only, and the
 * others need a header that the connector does not send. So a bucket that is not listed may still exist.
 */
const BLIND_SPOTS: Readonly<Partial<Record<string, BlindSpot>>> = { "r2.list": "default_jurisdiction_only" };
export type BlindSpot = "default_jurisdiction_only";
export const isBlindSpot = (state: Shortfall["state"]): state is BlindSpot => state === "default_jurisdiction_only";
export const hasBlindSpot = (kind: ResourceKind): boolean => (EXPECTED[kind] ?? []).some(([operation]) => BLIND_SPOTS[operation] !== undefined);

export interface Shortfall {
  readonly kind: ResourceKind;
  readonly account: string;
  readonly zone: string | null;
  readonly operation: string | null;
  readonly subject: Ref | null;
  /** `not_attempted` when no such read was started. A blind spot when it was complete and still cannot show everything. */
  readonly state: CoverageCell["state"] | "not_attempted" | BlindSpot;
}

export interface CoverageQuery {
  readonly zone?: string | null;
  /** Only this operation, for a tool kind that shares its inventory kind with others. */
  readonly operation?: string;
}

interface Index {
  readonly cells: ReadonlyMap<string, CoverageCell>;
  readonly parents: ReadonlyMap<string, readonly ResourceNode[]>;
  readonly answers: Map<string, readonly Shortfall[]>;
}
const indexes = new WeakMap<object, Index>();

function indexOf(snapshot: SnapshotBody): Index {
  const known = indexes.get(snapshot);
  if (known !== undefined) return known;
  const parents = new Map<string, ResourceNode[]>();
  for (const node of snapshot.nodes) {
    if (node.kind !== "worker" && node.kind !== "pages_project" && node.kind !== "queue" && node.kind !== "r2_bucket") continue;
    const key = `${node.kind}|${node.account}`;
    const nodes = parents.get(key);
    if (nodes === undefined) parents.set(key, [node]);
    else nodes.push(node);
  }
  const index: Index = { cells: new Map(snapshot.cells.map((cell) => [key(cell.operation, cell.account, cell.zone, cell.parent), cell])), parents, answers: new Map() };
  indexes.set(snapshot, index);
  return index;
}

/** Reads of this kind in this account that did not finish, never ran or cannot show everything. Empty means that nothing is left out. */
export function shortfalls(snapshot: Snapshot | SnapshotBody, kind: ResourceKind, account: string, query: CoverageQuery = {}): readonly Shortfall[] {
  const index = indexOf(snapshot);
  const cacheKey = JSON.stringify([kind, account, query.zone ?? null, query.operation ?? null]);
  const known = index.answers.get(cacheKey);
  if (known !== undefined) return known;
  const found = snapshot.plane === "observed" ? observed(snapshot, index, kind, account, query) : filesOf(snapshot, account);
  index.answers.set(cacheKey, found);
  return found;
}

function observed(snapshot: SnapshotBody, index: Index, kind: ResourceKind, account: string, query: CoverageQuery): readonly Shortfall[] {
  const found: Shortfall[] = [];
  const check = (operation: string, zone: string | null, subject: Ref | null): void => {
    if (query.operation !== undefined && query.operation !== operation) return;
    const state = index.cells.get(key(operation, account, zone, subject))?.state ?? "not_attempted";
    const open = state === "complete" ? BLIND_SPOTS[operation] : state;
    if (open !== undefined) found.push({ kind, account, zone, operation, subject, state: open });
  };
  const zones = (snapshot.accounts.find((item) => item.alias === account)?.zones ?? []).filter((zone) => query.zone == null || zone === query.zone);
  for (const [operation, level] of EXPECTED[kind] ?? []) {
    if (level === "zone") for (const zone of zones) check(operation, zone, null);
    // An account-wide read says nothing about a question that was limited to one zone of a zone collection.
    else check(operation, null, null);
  }
  for (const [parent, operation] of PER_PARENT[kind] ?? []) {
    if (query.operation !== undefined && query.operation !== operation) continue;
    // A parent that was missed has children nobody has seen.
    found.push(...shortfalls(snapshot, parent, account));
    for (const node of index.parents.get(`${parent}|${account}`) ?? []) check(operation, null, node.ref);
  }
  return found;
}

function filesOf(snapshot: SnapshotBody, account: string): readonly Shortfall[] {
  const cells = snapshot.cells.filter((cell) => cell.account === account);
  if (cells.length === 0) return [{ kind: "config", account, zone: null, operation: null, subject: null, state: "not_attempted" }];
  return cells.filter((cell) => cell.state !== "complete").map(({ kind, zone, operation, parent, state }) => ({ kind, account, zone, operation, subject: parent, state }));
}

/** Unfinished reads of what an account or zone contains. Other resources contain nothing that is read separately from them. */
export function containedShortfalls(snapshot: Snapshot | SnapshotBody, node: ResourceNode): readonly Shortfall[] {
  if (node.kind !== "account" && node.kind !== "zone") return [];
  if (snapshot.plane === "intended") return shortfalls(snapshot, "config", node.account);
  const kinds = Object.entries(EXPECTED) as [ResourceKind, NonNullable<(typeof EXPECTED)[ResourceKind]>][];
  if (node.kind === "account") return [...kinds.map(([kind]) => kind), ...(Object.keys(PER_PARENT) as ResourceKind[])].flatMap((kind) => shortfalls(snapshot, kind, node.account));
  return kinds.flatMap(([kind, reads]) => reads.filter(([, level]) => level === "zone").flatMap(([operation]) => shortfalls(snapshot, kind, node.account, { zone: node.zone, operation })));
}

function key(operation: string, account: string, zone: string | null, parent: Ref | null): string {
  return `${operation}|${account}|${zone ?? "-"}|${parent ?? "-"}`;
}
