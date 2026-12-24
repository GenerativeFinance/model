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
  readonly change: "added" | "removed" | "changed" | "unknown";
}

export interface Drift {
  readonly base: string;
  readonly next: string;
  readonly added: readonly NodeSummary[];
  readonly changed: readonly NodeChange[];
  /** Proven gone: a complete enumeration under the same filter did not include them. */
  readonly removed: readonly (NodeSummary & { readonly basis: RemovalBasis })[];
  /** Absent from the next snapshot for a reason that proves nothing. Never treat these as deleted. */
  readonly unknown: readonly (NodeSummary & { readonly reason: UnknownReason })[];
  readonly edges: readonly EdgeChange[];
  /** Fields one of the two scans could not read. Their values are not compared, so they are not reported as changed. */
  readonly unverified: readonly (NodeSummary & { readonly fields: readonly string[] })[];
  readonly unchanged: number;
  /** True only when nothing is unknown and every cell of the next scan is complete. */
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
  const cells = new Map(next.cells.map((cell) => [cell.id, cell]));
  const baseCells = new Map(base.cells.map((cell) => [cell.id, cell]));

  const added: NodeSummary[] = [];
  const changed: NodeChange[] = [];
  const unverified: (NodeSummary & { fields: readonly string[] })[] = [];
  const unreadBefore = unreadFields(base);
  const unreadNow = unreadFields(next);
  const gapsNow = subjectsWithGaps(next);
  let unchanged = 0;
  for (const node of next.nodes) {
    const old = before.get(node.ref);
    if (old === undefined) {
      added.push(summary(node));
      continue;
    }
    const fields = old.revision === node.revision ? [] : changedFields(old, node);
    // A field that vanished along with a failed read was not removed; it was not read.
    const unread = fields.filter(
      (item) => (item.after === null && unreadNow(node.ref, item.field)) || (item.before === null && unreadBefore(node.ref, item.field)),
    );
    const real = fields.filter((item) => !unread.includes(item));
    if (unread.length > 0) unverified.push({ ...summary(node), fields: unread.map((item) => item.field) });
    if (real.length > 0) changed.push({ ...summary(node), fields: real });
    else if (unread.length === 0) unchanged += 1;
  }

  const baseOwners = new Map<Ref, Ref[]>();
  for (const edge of base.edges) {
    if (edge.kind !== "placed_in") continue;
    const owners = baseOwners.get(edge.to);
    if (owners === undefined) baseOwners.set(edge.to, [edge.from]);
    else owners.push(edge.from);
  }
  const verdicts = new Map<Ref, RemovalBasis | UnknownReason>();
  const verdictFor = (node: ResourceNode): RemovalBasis | UnknownReason => {
    const known = verdicts.get(node.ref);
    if (known !== undefined) return known;
    const verdict = absence(node);
    verdicts.set(node.ref, verdict);
    return verdict;
  };
  const absence = (node: ResourceNode): RemovalBasis | UnknownReason => {
    if (node.identity === "derived") {
      // A place exists only through what is placed in it, so it is gone only when every one of those is settled.
      const owners = (baseOwners.get(node.ref) ?? []).map((ref) => before.get(ref) as ResourceNode);
      const settled = owners.every((owner) => (after.has(owner.ref) ? !gapsNow.has(owner.ref) : isRemoval(verdictFor(owner))));
      return settled ? "complete_scan" : "scan_incomplete";
    }
    const account = next.accounts.find((item) => item.alias === node.account);
    if (account === undefined || (node.zone !== null && !account.zones.includes(node.zone))) return "scope_changed";
    const cell = cells.get(node.cell);
    if (cell === undefined) {
      // The cell of a child is not visited once its parent is gone. That is a removal only if the parent's is proven.
      const parentRef = baseCells.get(node.cell)?.parent ?? null;
      const parent = parentRef === null ? undefined : before.get(parentRef);
      if (parent !== undefined && !after.has(parent.ref) && isRemoval(verdictFor(parent))) return "parent_removed";
      return "not_scanned";
    }
    if (cell.filter !== baseCells.get(node.cell)?.filter) return "scope_changed";
    return cell.state === "complete" ? "complete_scan" : "scan_incomplete";
  };

  const removed: (NodeSummary & { basis: RemovalBasis })[] = [];
  const unknown: (NodeSummary & { reason: UnknownReason })[] = [];
  for (const node of base.nodes) {
    if (after.has(node.ref)) continue;
    const verdict = verdictFor(node);
    if (isRemoval(verdict)) removed.push({ ...summary(node), basis: verdict });
    else unknown.push({ ...summary(node), reason: verdict });
  }

  const edges = compareEdges(base, next, after, (ref) => {
    const node = before.get(ref);
    return node !== undefined && !after.has(ref) && isRemoval(verdictFor(node));
  });
  const order = (a: NodeSummary, b: NodeSummary): number => compareText(a.kind, b.kind) || compareText(a.label, b.label) || compareText(a.ref, b.ref);
  return {
    base: base.digest,
    next: next.digest,
    added: added.sort(order),
    changed: changed.sort(order),
    removed: removed.sort(order),
    unknown: unknown.sort(order),
    edges,
    unverified: unverified.sort(order),
    unchanged,
    conclusive:
      unknown.length === 0 &&
      unverified.length === 0 &&
      !edges.some((edge) => edge.change === "unknown") && next.cells.every((cell) => cell.state === "complete"),
  };
}

function compareEdges(base: Snapshot, next: Snapshot, after: ReadonlyMap<Ref, ResourceNode>, gone: (ref: Ref) => boolean): readonly EdgeChange[] {
  const before = new Map(base.edges.map((edge) => [edgeKey(edge), edge]));
  const now = new Map(next.edges.map((edge) => [edgeKey(edge), edge]));
  const weak = new Set(next.unresolved.filter((item) => item.status !== "missing").map((item) => `${item.from}|${item.edge}`));
  const failed = incompleteReads(next);
  const gapped = subjectsWithGaps(next);
  const changes: EdgeChange[] = [];
  const push = (edge: ResourceEdge, change: EdgeChange["change"]): void => {
    changes.push({ from: edge.from, kind: edge.kind, to: edge.to, change });
  };
  for (const [key, edge] of now) {
    const old = before.get(key);
    if (old === undefined) push(edge, "added");
    else if (canonicalJson(old.attrs) !== canonicalJson(edge.attrs)) push(edge, "changed");
  }
  for (const [key, edge] of before) {
    if (now.has(key)) continue;
    if (gone(edge.from) || gone(edge.to)) {
      push(edge, "removed");
      continue;
    }
    // Both ends must still be seen and the operation that reported the edge must have run in full.
    const ends = after.has(edge.from) && after.has(edge.to);
    const from = after.get(edge.from);
    const { operation } = edge.provenance;
    const proven =
      ends &&
      from !== undefined &&
      !weak.has(`${edge.from}|${edge.kind}`) &&
      // A derived edge rests on several reads, so any gap at its source leaves it open.
      !(edge.provenance.source === "derived" && gapped.has(edge.from)) &&
      !failed.has(`${from.account}|${operation}`) &&
      !failed.has(`${edge.from}|${operation}`);
    push(edge, proven ? "removed" : "unknown");
  }
  return changes.sort((a, b) => compareText(edgeKey(a), edgeKey(b)));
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
};

function sideRead(gap: Gap): readonly string[] | undefined {
  const key = gap.operation ?? gap.code;
  return Object.hasOwn(SIDE_READS, key) ? SIDE_READS[key] : undefined;
}

function subjectsWithGaps(snapshot: Snapshot): ReadonlySet<Ref> {
  return new Set(snapshot.gaps.flatMap((gap) => (gap.subject === null || sideRead(gap) !== undefined ? [] : [gap.subject])));
}

function unreadFields(snapshot: Snapshot): (ref: Ref, field: string) => boolean {
  const all = subjectsWithGaps(snapshot);
  const some = new Set(snapshot.gaps.flatMap((gap) => (gap.subject === null ? [] : (sideRead(gap) ?? []).map((field) => `${gap.subject}|${field}`))));
  return (ref, field) => all.has(ref) || some.has(`${ref}|${field}`);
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
