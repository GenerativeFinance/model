/**
 * `cf_list`, `cf_search` and `cf_inspect` answered from a stored snapshot, in the shapes of Session A's v1 contracts.
 *
 * The types below repeat only the members used here, so this folder has no import that is missing on its own branch.
 * TypeScript checks them against `contracts/v1/ports.ts` wherever both are present. Nothing here reaches a provider.
 */
import { compareText } from "./canonical.ts";
import { isBlindSpot, shortfalls } from "./coverage.ts";
import { ResourceGraph } from "./graph.ts";
import { HANDLED, KIND_MAP, Locator, OPERATION_OF, ZONED, type HandleBinding, type LocateStatus, type ToolKind } from "./identities.ts";
import type { Scope } from "./scope.ts";
import type { Snapshot } from "./snapshot.ts";
import type { Attrs, AttrValue, EdgeKind, Ref, ResourceEdge, ResourceKind, ResourceNode } from "./types.ts";

export type { HandleBinding, ToolKind } from "./identities.ts";

interface Page {
  readonly limit: number;
  readonly cursor?: string | undefined;
}
interface CallCoverage {
  readonly complete: boolean;
  readonly gaps: string[];
  readonly nextCursor: string | null;
}
export interface CallScope {
  readonly context: { readonly project: string; readonly resources: readonly HandleBinding[] };
  readonly targets: readonly HandleBinding[];
  readonly clock: { now(): number };
  slice<T>(items: readonly T[], page: Page, revision: string): { readonly items: readonly T[]; readonly coverage: CallCoverage };
}

export type FailureReason = "dependency_missing" | "dependency_failed" | "provider_schema_changed" | "resource_not_assigned" | "unsupported_operation" | "request_malformed";

export interface HandlerOptions {
  /** The newest snapshot for this project and environment, with the grants it was scanned under. Null when there is none. */
  readonly load: (project: string, env: string) => { readonly snapshot: Snapshot; readonly scope: Scope } | null;
  /** Makes the connector's own error, normally `(reason) => new ConnectorError(reason)`. */
  readonly failure: (reason: FailureReason) => Error;
  readonly maxAgeMs: number;
}

type FieldValue = string | number | boolean | null;
interface Field {
  readonly name: string;
  readonly value: FieldValue;
}
interface ToolResource<K extends string> {
  ref: string;
  kind: K;
  label: string;
  revision: string | null;
}
interface ToolItem {
  ref: string | null;
  label: string;
  fields: Field[];
}
interface Common {
  readonly profile: string;
  readonly env: string;
}
export type InspectView = "summary" | "config" | "bindings" | "schema" | "routes" | "versions" | "builds" | "deployments" | "migrations" | "keys" | "objects" | "policies";

const MAX_TEXT = 1024;
/** Which relations each plural view shows, and from which side. */
const RELATED: Partial<Record<InspectView, readonly (readonly [EdgeKind, "out" | "in"])[]>> = {
  bindings: [["has_binding", "out"]],
  routes: [["routes_to", "in"], ["hosts", "in"]],
  versions: [["has_version", "out"]],
  builds: [["has_build", "out"]],
  deployments: [["has_deployment", "out"]],
  policies: [["protected_by", "out"], ["executes", "out"]],
};
const FACT_VIEWS: Partial<Record<InspectView, readonly string[]>> = {
  schema: ["schema_digest", "schema_objects"],
  migrations: ["migration_status", "migrations_applied", "migrations_pending"],
  keys: ["keys_seen", "keys_complete", "key_groups"],
  objects: ["objects_seen", "bytes_seen", "prefixes_read", "objects_complete", "objects_oldest", "objects_newest", "objects_undated", "storage_classes"],
};

/** Checking and indexing a large snapshot takes far longer than a lookup, and a sealed snapshot never changes. */
const indexes = new WeakMap<Snapshot, { readonly graph: ResourceGraph; readonly oldest: string }>();
export function indexed(snapshot: Snapshot): { readonly graph: ResourceGraph; readonly oldest: string } {
  let index = indexes.get(snapshot);
  if (index === undefined) {
    const oldest = snapshot.cells.reduce((time, cell) => (cell.observedAt < time ? cell.observedAt : time), snapshot.createdAt);
    index = { graph: new ResourceGraph(snapshot), oldest };
    indexes.set(snapshot, index);
  }
  return index;
}

/** An unreadable or future time counts as stale. */
export function isStale(observedAt: string, now: number, maxAgeMs: number): boolean {
  const age = now - Date.parse(observedAt);
  return !(age >= 0 && age <= maxAgeMs);
}

/** Handle under which the host keeps the snapshot that an answer came from. */
export function evidenceOf(snapshot: Snapshot): string {
  return `snapshot_${snapshot.digest.slice(0, 40)}`;
}

/** One snapshot seen through the handles of one caller. */
class View {
  readonly graph: ResourceGraph;
  readonly snapshot: Snapshot;
  readonly stale: boolean;
  readonly evidence: string;
  readonly #nodeOf = new Map<string, ResourceNode>();
  readonly #handleOf = new Map<Ref, HandleBinding>();
  readonly #statusOf = new Map<string, LocateStatus>();

  constructor(snapshot: Snapshot, scope: Scope, bindings: readonly HandleBinding[], now: number, maxAgeMs: number) {
    this.snapshot = snapshot;
    const { graph, oldest } = indexed(snapshot);
    this.graph = graph;
    this.stale = isStale(oldest, now, maxAgeMs);
    this.evidence = evidenceOf(snapshot);
    const locator = new Locator(this.graph, scope);
    for (const binding of bindings) {
      const { status, node } = locator.locate(binding);
      this.#statusOf.set(binding.ref, status);
      if (node === null) continue;
      this.#nodeOf.set(binding.ref, node);
      this.#handleOf.set(node.ref, binding);
    }
  }

  node(ref: string): ResourceNode | undefined {
    return this.#nodeOf.get(ref);
  }

  status(ref: string): LocateStatus | undefined {
    return this.#statusOf.get(ref);
  }

  handle(node: ResourceNode): HandleBinding | undefined {
    return this.#handleOf.get(node.ref);
  }

  /**
   * Codes that say what an enumeration of this kind missed. Empty only when every one of them was complete. What a list
   * can never show matters only if an assigned resource was not seen.
   */
  gapsOf(tool: ToolKind, accounts: ReadonlySet<string>, unseen: boolean, zone: string | null = null): string[] {
    const [kind] = KIND_MAP[tool];
    const operation = OPERATION_OF[tool];
    const codes = new Set<string>();
    for (const account of accounts) {
      for (const { state } of shortfalls(this.snapshot, kind, account, { zone, ...(operation === undefined ? {} : { operation }) })) {
        if (!isBlindSpot(state)) codes.add(state === "not_attempted" ? "not_scanned" : `scan_${state}`);
        else if (unseen) codes.add(state);
      }
    }
    if (accounts.size === 0) codes.add("not_scanned");
    if (this.stale) codes.add("snapshot_stale");
    return [...codes].sort();
  }
}

/** Pass the result as `ports.handlers`. Each handler reads the snapshot through the caller's own handles. */
/*
 * The return type is inferred, because the compiler has to see the exact shapes to check them against the contracts.
 */
export function inventoryHandlers(options: HandlerOptions) {
  const open = (input: Common, scope: CallScope): { view: View; mine: readonly HandleBinding[]; aliases: (bindings: readonly HandleBinding[]) => Set<string> } => {
    const found = options.load(scope.context.project, input.env);
    if (found === null) throw options.failure("dependency_missing");
    // A snapshot of another project must never be served, even when the host loads the wrong one.
    if (found.snapshot.project !== scope.context.project || found.scope.project !== scope.context.project) throw options.failure("dependency_missing");
    const mine = scope.context.resources.filter((item) => item.profile === input.profile && item.env === input.env);
    const names = new Map(found.scope.accounts.map((account) => [account.id, account.alias]));
    return {
      view: new View(found.snapshot, found.scope, mine, scope.clock.now(), options.maxAgeMs),
      mine,
      aliases: (bindings) => new Set(bindings.flatMap((item) => names.get(item.accountId) ?? [])),
    };
  };
  const resource = <K extends string>(view: View, binding: HandleBinding & { readonly kind: K }): ToolResource<K> => ({
    ref: binding.ref, kind: binding.kind, label: binding.label, revision: view.node(binding.ref)?.revision ?? null,
  });
  const covered = (base: CallCoverage, gaps: readonly string[]): CallCoverage => {
    const all = [...new Set([...base.gaps, ...gaps])].sort();
    return { complete: base.complete && all.length === 0, gaps: all.slice(0, 32), nextCursor: base.nextCursor };
  };

  return {
    cf_list: async <K extends ToolKind>(input: Common & { readonly kind: K; readonly page: Page }, scope: CallScope) => {
      const { view, mine, aliases } = open(input, scope);
      const [parent] = scope.targets;
      if (ZONED.has(input.kind) && parent?.zoneId == null) throw options.failure("request_malformed");
      const accounts = mine.filter((item) => item.kind === "account");
      // Two candidates are an error, never a default.
      if (parent === undefined && accounts.length !== 1) throw options.failure("request_malformed");
      const place = parent ?? (accounts[0] as HandleBinding);
      const zone = parent === undefined ? null : (view.node(parent.ref)?.zone ?? null);
      const wanted = mine
        .filter((item): item is HandleBinding & { kind: K } => item.kind === input.kind && item.accountId === place.accountId && (parent?.zoneId == null || item.zoneId === parent.zoneId))
        .sort((a, b) => compareText(a.label, b.label) || compareText(a.ref, b.ref));
      const seen = wanted.filter((item) => view.node(item.ref) !== undefined);
      const gaps = view.gapsOf(input.kind, aliases([place]), seen.length < wanted.length, zone);
      // Assigned by the host and not in the snapshot: the caller learns that one is missing, not which.
      if (seen.length < wanted.length) gaps.push("assigned_resource_not_seen");
      const { items, coverage } = scope.slice(seen.map((item) => resource(view, item)), input.page, view.snapshot.digest);
      return { data: { resources: [...items] }, coverage: covered(coverage, gaps), evidence: [view.evidence], revision: view.snapshot.digest };
    },

    cf_search: async <K extends ToolKind>(input: Common & { readonly kinds: readonly K[]; readonly prefix: string; readonly page: Page }, scope: CallScope) => {
      const { view, mine, aliases } = open(input, scope);
      const prefix = input.prefix.toLowerCase();
      const kinds = new Set<string>(input.kinds);
      const matches: { ref: string; field: string; revision: string | null }[] = [];
      for (const item of [...mine].sort((a, b) => compareText(a.label, b.label) || compareText(a.ref, b.ref))) {
        const node = view.node(item.ref);
        if (!kinds.has(item.kind) || node === undefined) continue;
        const field = item.label.toLowerCase().startsWith(prefix) ? "label" : ["hostname", "pattern"].find((name) => String(node.attrs[name] ?? "").toLowerCase().startsWith(prefix));
        if (field !== undefined) matches.push({ ref: item.ref, field, revision: node.revision });
      }
      const accounts = aliases(mine);
      const gaps = input.kinds.flatMap((kind) => view.gapsOf(kind, accounts, mine.some((item) => item.kind === kind && view.node(item.ref) === undefined)));
      const { items, coverage } = scope.slice(matches, input.page, view.snapshot.digest);
      return { data: { matches: [...items] }, coverage: covered(coverage, gaps), evidence: [view.evidence], revision: view.snapshot.digest };
    },

    cf_inspect: async <V extends InspectView>(input: Common & { readonly view: V; readonly page?: Page | undefined }, scope: CallScope) => {
      const { view } = open(input, scope);
      const [target] = scope.targets as readonly (HandleBinding & { readonly kind: ToolKind })[];
      if (target === undefined) throw options.failure("resource_not_assigned");
      const node = view.node(target.ref);
      if (node === undefined) throw options.failure("dependency_missing");
      const gaps = new Set<string>(view.stale ? ["snapshot_stale"] : []);
      const { graph, snapshot } = view;
      const named = FACT_VIEWS[input.view];
      const all = { ...node.attrs, ...node.facts };
      const fields = fieldsOf(named === undefined ? all : Object.fromEntries(named.flatMap((name) => (all[name] === undefined ? [] : [[name, all[name]]]))), gaps);
      if (named !== undefined && fields.length === 0) gaps.add("not_scanned");
      if (input.view === "migrations" && fields.length === 0) fields.push({ name: "migration_status", value: "unknown" });

      const relations = RELATED[input.view] ?? (input.view === "config" && node.kind === "queue" ? [["consumes", "in"] as const] : []);
      const items: ToolItem[] = [];
      const edges: { from: string; to: string; relation: string }[] = [];
      for (const [kind, direction] of relations) {
        for (const edge of graph.edges(node.ref, direction).filter((item) => item.kind === kind)) {
          const other = graph.node(direction === "out" ? edge.to : edge.from) as ResourceNode;
          // Kinds with handles are assigned one by one. Without a handle the caller learns only that something is withheld.
          if (HANDLED.has(other.kind) && view.handle(other) === undefined) {
            gaps.add("target_not_assigned");
            continue;
          }
          items.push(describe(view, other, edge, gaps, kind === "has_version" ? release(graph, node, other) : {}));
          const handle = view.handle(other);
          if (handle !== undefined) edges.push(direction === "out" ? { from: target.ref, to: handle.ref, relation: kind } : { from: handle.ref, to: target.ref, relation: kind });
          // A binding has no handle of its own, so the edge goes from the Worker to what it uses.
          if (kind === "has_binding") {
            for (const used of graph.neighbours(other.ref, "out", "targets")) {
              const to = view.handle(used);
              if (to === undefined) gaps.add("target_not_assigned");
              else edges.push({ from: target.ref, to: to.ref, relation: "uses" });
            }
          }
        }
      }
      for (const [kind] of relations) if (!childrenRead(snapshot, node, kind)) gaps.add("scan_incomplete");
      const ends = new Set<Ref>([node.ref, ...relations.flatMap(([kind, direction]) => graph.neighbours(node.ref, direction, kind).map((item) => item.ref))]);
      for (const item of snapshot.unresolved) if (ends.has(item.from) && relations.length > 0) gaps.add(`link_${item.status}`);
      for (const gap of snapshot.gaps) if (gap.subject === node.ref) gaps.add(gap.code);
      items.sort((a, b) => compareText(a.label, b.label) || compareText(JSON.stringify(a.fields), JSON.stringify(b.fields)));
      const unique = [...new Map(edges.map((edge) => [JSON.stringify(edge), edge])).values()];
      const page = input.page ?? { limit: 100 };
      const sliced = scope.slice(items, page, snapshot.digest);
      // A view without paging cannot continue, so it says that the rest is missing.
      if (input.page === undefined && sliced.coverage.nextCursor !== null) gaps.add("items_truncated");
      const base = input.page === undefined ? { ...sliced.coverage, complete: sliced.coverage.nextCursor === null, nextCursor: null } : sliced.coverage;
      return {
        data: { resource: resource(view, target), view: input.view, fields, items: [...sliced.items], edges: unique.slice(0, 1000) },
        coverage: covered(base, [...gaps]), evidence: [view.evidence], revision: node.revision,
      };
    },
  };
}

/** Which cell has to be complete before a list of relations is complete. */
function childrenRead(snapshot: Snapshot, node: ResourceNode, relation: EdgeKind): boolean {
  const kinds: Partial<Record<EdgeKind, readonly ResourceKind[]>> = {
    has_binding: ["binding"], has_version: ["version"], has_build: ["build"], has_deployment: ["deployment"], consumes: ["queue_consumer"],
    routes_to: ["route"], hosts: ["domain"], protected_by: ["security_policy"], executes: ["security_policy"],
  };
  const wanted = kinds[relation] ?? [];
  return wanted.every((kind) => !shortfalls(snapshot, kind, node.account).some((item) => item.kind === kind && (item.subject === null || item.subject === node.ref)));
}

/** How a version is used and where it came from. Only links that the scan proved are stated; the others stay out. */
function release(graph: ResourceGraph, worker: ResourceNode, version: ResourceNode): Attrs {
  const [deployment] = graph.neighbours(worker.ref, "out", "serves_via");
  const active = deployment === undefined ? undefined : graph.edges(deployment.ref, "out", "activates").find((edge) => edge.to === version.ref);
  const [build] = graph.neighbours(version.ref, "out", "built_from");
  return {
    active_percentage: deployment === undefined ? null : (active?.attrs["percentage"] ?? 0),
    build_linked: build !== undefined,
    build_branch: build?.attrs["branch"] ?? null,
  };
}

function describe(view: View, node: ResourceNode, edge: ResourceEdge, gaps: Set<string>, extra: Attrs): ToolItem {
  const handle = view.handle(node);
  return { ref: handle?.ref ?? null, label: handle?.label ?? node.label, fields: fieldsOf({ kind: node.kind, ...node.attrs, ...node.facts, ...edge.attrs, ...extra }, gaps).slice(0, 64) };
}

function fieldsOf(values: Readonly<Record<string, AttrValue>>, gaps: Set<string>): Field[] {
  return Object.entries(values)
    .sort(([a], [b]) => compareText(a, b))
    .flatMap(([name, value]): Field[] => {
      const plain: FieldValue = typeof value === "object" && value !== null ? value.join(", ") : typeof value === "number" && !Number.isSafeInteger(value) ? String(value) : value;
      if (typeof plain === "string" && plain.length > MAX_TEXT) {
        gaps.add("field_too_long");
        return [];
      }
      return [{ name, value: plain }];
    });
}

