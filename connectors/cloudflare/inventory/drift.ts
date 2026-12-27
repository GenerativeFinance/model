import { canonicalJson, compareText, digestOf } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import { edgeKey } from "./identity.ts";
import type { Snapshot } from "./snapshot.ts";
import type { AttrValue, EdgeKind, Gap, Ref, ResourceEdge, ResourceKind, ResourceNode } from "./types.ts";

export interface NodeSummary {
  readonly ref: Ref;
  readonly kind: ResourceKind;
  readonly label: string;
  readonly account: string;
}

export interface NodeChange extends NodeSummary {
  readonly fields: readonly { readonly field: string; readonly before: AttrValue; readonly after: AttrValue }[];
}

export type RemovalBasis = "complete_scan" | "parent_removed";
export type UnknownReason = "scan_incomplete" | "not_scanned" | "scope_changed";

export interface EdgeChange {
  readonly from: Ref;
  readonly kind: EdgeKind;
  readonly to: Ref;
  /** `discovered` and `unknown`: seen in one snapshot only, while the read of the other was not complete. */
  readonly change: "added" | "removed" | "changed" | "discovered" | "unknown";
}

export interface Drift {
  readonly base: string;
  readonly next: string;
  /** Proven new: a complete enumeration in the base under the same filter did not include them. */
  readonly added: readonly NodeSummary[];
  /** Seen now, but the base could not have shown them. They may have existed all along. */
  readonly discovered: readonly (NodeSummary & { readonly reason: UnknownReason })[];
  readonly changed: readonly NodeChange[];
  /** Proven gone: a complete enumeration under the same filter did not include them. */
  readonly removed: readonly (NodeSummary & { readonly basis: RemovalBasis })[];
  /** Absent from the next snapshot for a reason that proves nothing. Never treat these as deleted. */
  readonly unknown: readonly (NodeSummary & { readonly reason: UnknownReason })[];
  readonly edges: readonly EdgeChange[];
  /** Fields one of the two scans could not read. Their values are not compared, so they are not reported as changed. */
  readonly unverified: readonly (NodeSummary & { readonly fields: readonly string[] })[];
  readonly unchanged: number;
  /** True only when nothing is unknown or merely discovered and every cell of the next scan is complete. */
  readonly conclusive: boolean;
}

/** Compare two snapshots of the same project and plane. */
export function compareSnapshots(base: Snapshot, next: Snapshot): Drift {
  if (base.project !== next.project || base.plane !== next.plane) {
    throw new InventoryError("conflict", "snapshots belong to different projects or planes");
  }
  if (base.integration !== next.integration) throw new InventoryError("conflict", "mock and live snapshots cannot be compared");
  const before = new Map(base.nodes.map((node) => [node.ref, node]));
  const after = new Map(next.nodes.map((node) => [node.ref, node]));
  const goneFrom = judge(base, next);
  const newSince = judge(next, base);

  const added: NodeSummary[] = [];
  const discovered: (NodeSummary & { reason: UnknownReason })[] = [];
  const changed: NodeChange[] = [];
  const unverified: (NodeSummary & { fields: readonly string[] })[] = [];
  const unreadBefore = unreadFields(base);
  const unreadNow = unreadFields(next);
  let unchanged = 0;
  for (const node of next.nodes) {
    const old = before.get(node.ref);
    if (old === undefined) {
      const verdict = newSince(node);
      if (isRemoval(verdict)) added.push(summary(node));
      else discovered.push({ ...summary(node), reason: verdict });
      continue;
    }
    const fields = old.revision === node.revision ? [] : changedFields(old, node);
    // A field that vanished along with a failed read was not removed; it was not read.
    const unread = fields.filter(
      (item) => (isBlank(item.after) && unreadNow(node.ref, item.field)) || (isBlank(item.before) && unreadBefore(node.ref, item.field)),
    );
    const real = fields.filter((item) => !unread.includes(item));
    if (unread.length > 0) unverified.push({ ...summary(node), fields: unread.map((item) => item.field) });
    if (real.length > 0) changed.push({ ...summary(node), fields: real });
    else if (unread.length === 0) unchanged += 1;
  }

  const removed: (NodeSummary & { basis: RemovalBasis })[] = [];
  const unknown: (NodeSummary & { reason: UnknownReason })[] = [];
  for (const node of base.nodes) {
    if (after.has(node.ref)) continue;
    const verdict = goneFrom(node);
    if (isRemoval(verdict)) removed.push({ ...summary(node), basis: verdict });
    else unknown.push({ ...summary(node), reason: verdict });
  }

  const edges = compareEdges(base, next, goneFrom, newSince);
  const order = (a: NodeSummary, b: NodeSummary): number => compareText(a.kind, b.kind) || compareText(a.label, b.label) || compareText(a.ref, b.ref);
  return {
    base: base.digest,
    next: next.digest,
    added: added.sort(order),
    discovered: discovered.sort(order),
    changed: changed.sort(order),
    removed: removed.sort(order),
    unknown: unknown.sort(order),
    edges,
    unverified: unverified.sort(order),
    unchanged,
    conclusive:
      unknown.length === 0 &&
      discovered.length === 0 &&
      unverified.length === 0 &&
      !edges.some((edge) => edge.change === "unknown" || edge.change === "discovered") &&
      next.cells.every((cell) => cell.state === "complete"),
  };
}

type Verdict = RemovalBasis | UnknownReason;

/** Says why a node of `from` is not in `to`: proven by a complete read of `to`, or not proven at all. */
function judge(from: Snapshot, to: Snapshot): (node: ResourceNode) => Verdict {
  const before = new Map(from.nodes.map((node) => [node.ref, node]));
  const after = new Set(to.nodes.map((node) => node.ref));
  const cells = new Map(to.cells.map((cell) => [cell.id, cell]));
  const ownCells = new Map(from.cells.map((cell) => [cell.id, cell]));
  const gapped = subjectsWithGaps(to);
  const owners = new Map<Ref, Ref[]>();
  for (const edge of from.edges) {
    if (edge.kind !== "placed_in") continue;
    const known = owners.get(edge.to);
    if (known === undefined) owners.set(edge.to, [edge.from]);
    else known.push(edge.from);
  }
  const verdicts = new Map<Ref, Verdict>();
  const verdictFor = (node: ResourceNode): Verdict => {
    const known = verdicts.get(node.ref);
    if (known !== undefined) return known;
    const verdict = absence(node);
    verdicts.set(node.ref, verdict);
    return verdict;
  };
  const absence = (node: ResourceNode): Verdict => {
    if (node.identity === "derived") {
      // A place exists only through what is placed in it, so it is gone only when every one of those is settled.
      const placed = (owners.get(node.ref) ?? []).map((ref) => before.get(ref) as ResourceNode);
      const settled = placed.every((owner) => (after.has(owner.ref) ? !gapped.has(owner.ref) : isRemoval(verdictFor(owner))));
      return settled ? "complete_scan" : "scan_incomplete";
    }
    if (!sameScope(node, from, to)) return "scope_changed";
    const cell = cells.get(node.cell);
    if (cell === undefined) {
      // The cell of a child is not visited once its parent is gone. That is a removal only if the parent's is proven.
      const parentRef = ownCells.get(node.cell)?.parent ?? null;
      const parent = parentRef === null ? undefined : before.get(parentRef);
      if (parent !== undefined && !after.has(parent.ref) && isRemoval(verdictFor(parent))) return "parent_removed";
      return "not_scanned";
    }
    if (cell.filter !== ownCells.get(node.cell)?.filter) return "scope_changed";
    return cell.state === "complete" ? "complete_scan" : "scan_incomplete";
  };
  return verdictFor;
}

/** A renamed environment gives every resource a new ref, so it is a change of the grant and not of the estate. */
function sameScope(node: ResourceNode, from: Snapshot, to: Snapshot): boolean {
  const envIn = (snapshot: Snapshot): string | null | undefined => {
    const account = snapshot.accounts.find((item) => item.alias === node.account);
    if (account === undefined || node.zone === null) return account?.env;
    const index = account.zones.indexOf(node.zone);
    return index < 0 ? undefined : account.zoneEnvs[index];
  };
  const now = envIn(to);
  return now !== undefined && now === envIn(from);
}

function compareEdges(base: Snapshot, next: Snapshot, goneFrom: (node: ResourceNode) => Verdict, newSince: (node: ResourceNode) => Verdict): readonly EdgeChange[] {
  const before = new Map(base.edges.map((edge) => [edgeKey(edge), edge]));
  const now = new Map(next.edges.map((edge) => [edgeKey(edge), edge]));
  const failedBefore = incompleteReads(base);
  const failedNow = incompleteReads(next);
  const changes: EdgeChange[] = [];
  const push = (edge: ResourceEdge, change: EdgeChange["change"]): void => {
    changes.push({ from: edge.from, kind: edge.kind, to: edge.to, change });
  };
  const isNew = absentEdges(next, base, newSince);
  for (const [key, edge] of now) {
    const old = before.get(key);
    const source = `${edge.from}|${edge.provenance.operation}`;
    if (old === undefined) push(edge, isNew(edge) ? "added" : "discovered");
    else if (canonicalJson(old.attrs) !== canonicalJson(edge.attrs)) push(edge, failedBefore.has(source) || failedNow.has(source) ? "unknown" : "changed");
  }
  const isGone = absentEdges(base, next, goneFrom);
  for (const [key, edge] of before) if (!now.has(key)) push(edge, isGone(edge) ? "removed" : "unknown");
  return changes.sort((a, b) => compareText(edgeKey(a), edgeKey(b)));
}

/** Is it proven that an edge of `from` does not exist in `to`? */
function absentEdges(from: Snapshot, to: Snapshot, verdictFor: (node: ResourceNode) => Verdict): (edge: ResourceEdge) => boolean {
  const before = new Map(from.nodes.map((node) => [node.ref, node]));
  const after = new Map(to.nodes.map((node) => [node.ref, node]));
  const weak = new Set(to.unresolved.filter((item) => item.status !== "missing").map((item) => `${item.from}|${item.edge}`));
  const failed = incompleteReads(to);
  const gapped = subjectsWithGaps(to);
  const gone = (ref: Ref): boolean => !after.has(ref) && isRemoval(verdictFor(before.get(ref) as ResourceNode));
  return (edge) => {
    if (gone(edge.from) || gone(edge.to)) return true;
    // Otherwise both ends must still be seen and the operation that reported the edge must have run in full.
    const source = after.get(edge.from);
    const { operation } = edge.provenance;
    return (
      source !== undefined &&
      after.has(edge.to) &&
      !weak.has(`${edge.from}|${edge.kind}`) &&
      // A derived edge rests on several reads, so any gap at its source leaves it open.
      !(edge.provenance.source === "derived" && gapped.has(edge.from)) &&
      !failed.has(`${source.account}|${operation}`) &&
      !failed.has(`${edge.from}|${operation}`)
    );
  };
}

/** Operations that did not finish, by account and by the node they were read for. */
function incompleteReads(snapshot: Snapshot): ReadonlySet<string> {
  const reads = new Set<string>();
  for (const cell of snapshot.cells) if (cell.state !== "complete") reads.add(`${cell.account}|${cell.operation}`);
  for (const gap of snapshot.gaps) if (gap.subject !== null && gap.operation !== null) reads.add(`${gap.subject}|${gap.operation}`);
  return reads;
}

/**
 * Reads that only add the named fields to a record already seen. A gap in one of them says nothing about other fields
 * or about relationships. Any read that is not listed here is taken to matter for everything.
 */
const SIDE_READS: Readonly<Record<string, readonly string[]>> = {
  "d1.schema": ["schema_digest", "schema_objects", "migration_status"],
  ledger_missing: ["migration_status", "migrations_applied", "migrations_pending"],
  "workers.source": ["source_match", "source_digest"],
  "r2.objects": [],
  "kv.keys": [],
  "zone_settings.get": ["tls_settings", "hsts"],
  "workers.subdomain": ["workers_dev", "preview_urls"],
  "r2.managed_domain": ["public_address"],
  "r2.custom_domains": ["public_domains"],
  "r2.cors": ["cors"],
};
/**
 * Fields that a finished read always fills. A blank one was not read, also when no gap says so: the read was not
 * confirmed yet, or the snapshot is older than the field. Without this rule the first read would look like a change.
 */
const ALWAYS_FILLED: ReadonlySet<string> = new Set(["tls_settings", "hsts", "effects", "scopes", "preview_urls", "workers_dev", "public_address", "public_domains", "cors"]);

function sideRead(gap: Gap): readonly string[] | undefined {
  const key = gap.operation ?? gap.code;
  return Object.hasOwn(SIDE_READS, key) ? SIDE_READS[key] : undefined;
}

function subjectsWithGaps(snapshot: Snapshot): ReadonlySet<Ref> {
  return new Set(snapshot.gaps.flatMap((gap) => (gap.subject === null || sideRead(gap) !== undefined ? [] : [gap.subject])));
}

/** Fields that a snapshot could not read. A blank in one of them is not a value. */
export function unreadFields(snapshot: Snapshot): (ref: Ref, field: string) => boolean {
  const all = subjectsWithGaps(snapshot);
  const observed = snapshot.plane === "observed";
  const some = new Set(snapshot.gaps.flatMap((gap) => (gap.subject === null ? [] : (sideRead(gap) ?? []).map((field) => `${gap.subject}|${field}`))));
  return (ref, field) => (observed && ALWAYS_FILLED.has(field)) || all.has(ref) || some.has(`${ref}|${field}`);
}

function changedFields(before: ResourceNode, after: ResourceNode): NodeChange["fields"] {
  const fields: { field: string; before: AttrValue; after: AttrValue }[] = [];
  if (before.label !== after.label) fields.push({ field: "label", before: before.label, after: after.label });
  const names = [...new Set([...Object.keys(before.attrs), ...Object.keys(after.attrs)])].sort(compareText);
  for (const name of names) {
    const old = before.attrs[name] ?? null;
    const now = after.attrs[name] ?? null;
    if (digestOf(old) !== digestOf(now)) fields.push({ field: name, before: old, after: now });
  }
  return fields;
}

/** `unknown` is how a field says that it was not read. */
export function isBlank(value: AttrValue): boolean {
  return value === null || value === "unknown";
}

function isRemoval(verdict: RemovalBasis | UnknownReason): verdict is RemovalBasis {
  return verdict === "complete_scan" || verdict === "parent_removed";
}

function summary(node: ResourceNode): NodeSummary {
  return { ref: node.ref, kind: node.kind, label: node.label, account: node.account };
}

export interface Freshness {
  readonly cell: string;
  readonly kind: ResourceKind;
  readonly account: string;
  readonly zone: string | null;
  readonly ageMs: number;
  readonly stale: boolean;
}

/** Age of every coverage cell. A reading from the future is stale, because its clock cannot be trusted. */
export function freshness(snapshot: Snapshot, now: number, maxAgeMs: number): readonly Freshness[] {
  return snapshot.cells.map((cell) => {
    const ageMs = now - Date.parse(cell.observedAt);
    return { cell: cell.id, kind: cell.kind, account: cell.account, zone: cell.zone, ageMs, stale: !(ageMs >= 0 && ageMs <= maxAgeMs) };
  });
}
