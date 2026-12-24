import { compareText } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import { graphProblems, type SnapshotBody } from "./snapshot.ts";
import { EDGE_RULES, type EdgeKind, type Ref, type ResourceEdge, type ResourceNode } from "./types.ts";

export type Direction = "out" | "in";

export interface TraverseOptions {
  readonly direction: Direction;
  readonly follow: (edge: ResourceEdge) => boolean;
  /** Nodes that must not be entered or shown. */
  readonly visible?: (node: ResourceNode) => boolean;
  readonly maxDepth?: number;
  readonly maxNodes?: number;
}

export interface Visit {
  readonly node: ResourceNode;
  readonly depth: number;
  /** Edges from the start to this node, in walking order. A shortest path, so it doubles as the explanation. */
  readonly path: readonly ResourceEdge[];
}

export interface Traversal {
  readonly visits: readonly Visit[];
  /** A limit stopped the walk before it ran out of edges. */
  readonly truncated: boolean;
  /** At least one neighbour was withheld by policy. */
  readonly withheld: boolean;
}

/** Read-only index over one snapshot. */
export class ResourceGraph {
  readonly snapshot: SnapshotBody;
  readonly #nodes: ReadonlyMap<Ref, ResourceNode>;
  readonly #out = new Map<Ref, ResourceEdge[]>();
  readonly #in = new Map<Ref, ResourceEdge[]>();

  constructor(snapshot: SnapshotBody) {
    const [problem] = graphProblems(snapshot);
    if (problem !== undefined) throw new InventoryError("invalid", `graph is not valid: ${problem}`);
    this.snapshot = snapshot;
    this.#nodes = new Map(snapshot.nodes.map((node) => [node.ref, node]));
    for (const edge of snapshot.edges) {
      push(this.#out, edge.from, edge);
      push(this.#in, edge.to, edge);
    }
  }

  node(ref: Ref): ResourceNode | undefined {
    return this.#nodes.get(ref);
  }

  nodes(): Iterable<ResourceNode> {
    return this.#nodes.values();
  }

  edges(ref: Ref, direction: Direction, kind?: EdgeKind): readonly ResourceEdge[] {
    const edges = (direction === "out" ? this.#out : this.#in).get(ref) ?? [];
    return kind === undefined ? edges : edges.filter((edge) => edge.kind === kind);
  }

  /** Neighbours along one edge kind, ordered by ref. */
  neighbours(ref: Ref, direction: Direction, kind: EdgeKind): readonly ResourceNode[] {
    return this.edges(ref, direction, kind)
      .map((edge) => this.#nodes.get(direction === "out" ? edge.to : edge.from))
      .filter((node): node is ResourceNode => node !== undefined);
  }

  /** Breadth-first walk. Each node is visited once, from the nearest start, so cycles end, and equal inputs give equal order. */
  traverse(start: Ref | readonly Ref[], options: TraverseOptions): Traversal {
    const { direction, follow, visible, maxDepth = Number.POSITIVE_INFINITY, maxNodes = Number.POSITIVE_INFINITY } = options;
    const starts = typeof start === "string" ? [start] : start;
    const parent = new Map<Ref, ResourceEdge | null>(starts.map((ref) => [ref, null]));
    const visits: { node: ResourceNode; depth: number }[] = [];
    let frontier: Ref[] = [...starts];
    let truncated = false;
    let withheld = false;
    for (let depth = 1; frontier.length > 0; depth += 1) {
      const next: Ref[] = [];
      for (const ref of frontier) {
        for (const edge of this.edges(ref, direction)) {
          if (!follow(edge)) continue;
          const other = direction === "out" ? edge.to : edge.from;
          if (parent.has(other)) continue;
          const node = this.#nodes.get(other) as ResourceNode;
          if (visible !== undefined && !visible(node)) {
            withheld = true;
            continue;
          }
          if (depth > maxDepth || visits.length >= maxNodes) {
            truncated = true;
            continue;
          }
          parent.set(other, edge);
          visits.push({ node, depth });
          next.push(other);
        }
      }
      frontier = next;
    }
    const pathTo = (ref: Ref): readonly ResourceEdge[] => {
      const path: ResourceEdge[] = [];
      for (let edge = parent.get(ref); edge; edge = parent.get(direction === "out" ? edge.from : edge.to)) path.push(edge);
      return path.reverse();
    };
    visits.sort((a, b) => a.depth - b.depth || compareText(a.node.kind, b.node.kind) || compareText(a.node.label, b.node.label) || compareText(a.node.ref, b.node.ref));
    return {
      visits: visits.map(({ node, depth }) => ({
        node,
        depth,
        // Built on demand: most callers of a large walk read only a few paths.
        get path() {
          return pathTo(node.ref);
        },
      })),
      truncated,
      withheld,
    };
  }

  /** What would feel a change to `ref`: nodes that depend on it, directly or not. */
  dependents(ref: Ref | readonly Ref[], options: Partial<TraverseOptions> = {}): Traversal {
    return this.traverse(ref, { direction: "in", follow: isDependency, ...options });
  }

  /** What `ref` needs in order to work. */
  dependencies(ref: Ref, options: Partial<TraverseOptions> = {}): Traversal {
    return this.traverse(ref, { direction: "out", follow: isDependency, ...options });
  }
}

export function isDependency(edge: ResourceEdge): boolean {
  return EDGE_RULES[edge.kind].dependency === "forward";
}

export function isContainment(edge: ResourceEdge): boolean {
  return EDGE_RULES[edge.kind].dependency === "containment";
}

function push(map: Map<Ref, ResourceEdge[]>, key: Ref, edge: ResourceEdge): void {
  const edges = map.get(key);
  if (edges === undefined) map.set(key, [edge]);
  else edges.push(edge);
}
