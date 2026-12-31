import { ATTRIBUTES } from "./attributes.ts";
import { compareText, digestOf } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import { edgeKey, fingerprint, isRef } from "./identity.ts";
import { isRecord } from "./text.ts";
import {
  EDGE_RULES,
  GAP_CODES,
  RESOURCE_KINDS,
  type CoverageCell,
  type EdgeKind,
  type Gap,
  type Integration,
  type Plane,
  type Ref,
  type ResourceEdge,
  type ResourceKind,
  type ResourceNode,
  type UnresolvedReference,
} from "./types.ts";

export const SNAPSHOT_SCHEMA = "cf-discovery.snapshot/1";

export interface SnapshotBody {
  readonly project: string;
  readonly plane: Plane;
  readonly integration: Integration;
  readonly createdAt: string;
  readonly scopeDigest: string;
  readonly policyRevision: string;
  /** Aliases only. Provider ids stay with the host. */
  readonly accounts: readonly {
    readonly alias: string;
    /** Environment alias of the account and, in the order of `zones`, of each zone. Null for files, which mix environments. */
    readonly env: string | null;
    readonly zones: readonly string[];
    readonly zoneEnvs: readonly string[];
  }[];
  readonly nodes: readonly ResourceNode[];
  readonly edges: readonly ResourceEdge[];
  readonly unresolved: readonly UnresolvedReference[];
  readonly cells: readonly CoverageCell[];
  readonly gaps: readonly Gap[];
}

export interface Snapshot extends SnapshotBody {
  readonly schema: typeof SNAPSHOT_SCHEMA;
  /** Same configuration and coverage give the same value, whenever and in whatever order they were read. */
  readonly contentDigest: string;
  /** Covers every field, times included. Detects any edit of a stored snapshot. */
  readonly digest: string;
}

/** Sealed or verified here and frozen since, so they need no second check. */
const trusted = new WeakSet<object>();
const validGraphs = new WeakSet<object>();

export function isImmutableSnapshot(body: SnapshotBody): boolean {
  return trusted.has(body);
}
function trust(snapshot: Snapshot): Snapshot {
  freeze(snapshot);
  trusted.add(snapshot);
  return snapshot;
}

/** Freezes a value and everything in it. A record that a caller can edit is not a record. */
export function freeze<T>(value: T): T {
  if (typeof value !== "object" || value === null) return value;
  for (const item of Object.values(value)) freeze(item);
  return Object.freeze(value);
}

export function sealSnapshot(body: SnapshotBody): Snapshot {
  const sorted: SnapshotBody = {
    ...body,
    nodes: [...body.nodes].sort((a, b) => compareText(a.ref, b.ref)),
    edges: [...body.edges].sort(compareEdges),
    unresolved: sortedBy(body.unresolved, digestOf),
    cells: [...body.cells].sort((a, b) => compareText(a.id, b.id)),
    gaps: sortedBy(body.gaps, digestOf),
  };
  const content = {
    project: sorted.project,
    plane: sorted.plane,
    integration: sorted.integration,
    scope: sorted.scopeDigest,
    nodes: sorted.nodes.map((node) => [node.ref, node.revision]),
    edges: sorted.edges.map((edge) => [edgeKey(edge), edge.attrs]),
    unresolved: sorted.unresolved,
    cells: sorted.cells.map(({ observedAt: _observedAt, ...cell }) => cell),
    gaps: sorted.gaps,
  };
  const sealed = { schema: SNAPSHOT_SCHEMA, ...sorted, contentDigest: digestOf(content) } as const;
  return trust({ ...sealed, digest: digestOf(sealed) });
}

export type GraphProblem =
  | "malformed_node"
  | "duplicate_node"
  | "undeclared_attribute"
  | "revision_mismatch"
  | "malformed_edge"
  | "duplicate_edge"
  | "missing_endpoint"
  | "invalid_edge_kinds"
  | "cross_account_edge"
  | "malformed_cell"
  | "unknown_cell"
  | "malformed_gap"
  | "digest_mismatch";

/** Structural check of a graph from any source. Returns one problem per defect; an empty list means it is usable. */
export function graphProblems(snapshot: Pick<SnapshotBody, "nodes" | "edges" | "cells" | "gaps">): readonly GraphProblem[] {
  if (validGraphs.has(snapshot)) return [];
  const problems: GraphProblem[] = [];
  const nodes = new Map<Ref, ResourceNode>();
  const cells = new Set<string>();
  for (const cell of snapshot.cells) {
    if (!isRecord(cell) || typeof cell.id !== "string" || !isKind(cell.kind) || typeof cell.state !== "string") problems.push("malformed_cell");
    else cells.add(cell.id);
  }
  for (const node of snapshot.nodes) {
    if (!wellFormedNode(node)) {
      problems.push("malformed_node");
      continue;
    }
    if (nodes.has(node.ref)) problems.push("duplicate_node");
    nodes.set(node.ref, node);
    const lists = ATTRIBUTES[node.kind];
    if (Object.keys(node.attrs).some((name) => !lists.attrs.includes(name)) || Object.keys(node.facts).some((name) => !lists.facts.includes(name))) {
      problems.push("undeclared_attribute");
    }
    if (fingerprint(node.kind, node.label, node.attrs) !== node.revision) problems.push("revision_mismatch");
    if (node.identity === "provider" && !cells.has(node.cell)) problems.push("unknown_cell");
  }
  const seen = new Set<string>();
  for (const edge of snapshot.edges) {
    if (!isRecord(edge) || !isRef(edge.from) || !isRef(edge.to) || !Object.hasOwn(EDGE_RULES, edge.kind as string)) {
      problems.push("malformed_edge");
      continue;
    }
    const key = edgeKey(edge);
    if (seen.has(key)) problems.push("duplicate_edge");
    seen.add(key);
    const from = nodes.get(edge.from);
    const to = nodes.get(edge.to);
    if (from === undefined || to === undefined) {
      problems.push("missing_endpoint");
      continue;
    }
    const rule = EDGE_RULES[edge.kind as EdgeKind];
    if (!(rule.from as readonly ResourceKind[]).includes(from.kind) || !(rule.to as readonly ResourceKind[]).includes(to.kind)) {
      problems.push("invalid_edge_kinds");
    }
    if (from.account !== to.account) problems.push("cross_account_edge");
  }
  for (const gap of snapshot.gaps) {
    if (!isRecord(gap) || !(GAP_CODES as readonly unknown[]).includes(gap.code) || !isKind(gap.kind)) problems.push("malformed_gap");
  }
  if (problems.length === 0 && trusted.has(snapshot)) validGraphs.add(snapshot);
  return problems;
}

/** Load a stored snapshot. A tampered, truncated or older-schema file is refused as a whole. */
export function parseSnapshot(text: string): Snapshot {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw new InventoryError("invalid", "snapshot is not JSON");
  }
  return verifySnapshot(value);
}

/** Checks schema, digest and graph of a snapshot that was not sealed here. */
export function verifySnapshot(value: unknown): Snapshot {
  if (typeof value === "object" && value !== null && trusted.has(value)) return value as Snapshot;
  if (!isRecord(value) || value["schema"] !== SNAPSHOT_SCHEMA) throw new InventoryError("invalid", "snapshot schema is not supported");
  for (const field of ["nodes", "edges", "cells", "gaps", "unresolved", "accounts"]) {
    if (!Array.isArray(value[field])) throw new InventoryError("invalid", `snapshot ${field} is not a list`);
  }
  const { digest, ...rest } = value;
  if (typeof digest !== "string" || digestOf(rest) !== digest) throw new InventoryError("conflict", "snapshot digest does not match its content");
  const snapshot = value as unknown as Snapshot;
  const [problem] = graphProblems(snapshot);
  if (problem !== undefined) throw new InventoryError("invalid", `snapshot graph is not valid: ${problem}`);
  return trust(snapshot);
}

function wellFormedNode(node: unknown): node is ResourceNode {
  return (
    isRecord(node) &&
    isRef(node["ref"]) &&
    isKind(node["kind"]) &&
    typeof node["label"] === "string" &&
    typeof node["account"] === "string" &&
    typeof node["cell"] === "string" &&
    isRecord(node["attrs"]) &&
    isRecord(node["facts"]) &&
    isRecord(node["provenance"])
  );
}

function isKind(value: unknown): value is ResourceKind {
  return (RESOURCE_KINDS as readonly unknown[]).includes(value);
}

/** Order by the same fields and delimiters as edgeKey without building a key for each comparison. */
function compareEdges(a: ResourceEdge, b: ResourceEdge): number {
  if (a.from.length !== b.from.length) return compareText(edgeKey(a), edgeKey(b));
  return compareText(a.from, b.from) || (a.kind === b.kind ? compareText(a.to, b.to) : compareText(`${a.kind}|`, `${b.kind}|`));
}

function sortedBy<T>(items: readonly T[], key: (item: T) => string): readonly T[] {
  return items
    .map((item) => [key(item), item] as const)
    .sort(([a], [b]) => compareText(a, b))
    .map(([, item]) => item);
}
