/** Agent-facing reads over one snapshot: list, inspect, search, traverse. Policy is asked again for every result. */
import { createHmac, timingSafeEqual } from "node:crypto";
import { GAP_FOR_STATUS } from "./builder.ts";
import { compareText, digestOf } from "./canonical.ts";
import { card, type Card } from "./card.ts";
import { containedShortfalls, isBlindSpot, shortfalls, type Shortfall } from "./coverage.ts";
import type { ErrorCode } from "./errors.ts";
import { ResourceGraph, type Direction } from "./graph.ts";
import { isRef } from "./identity.ts";
import { evidence, type MissingEvidence } from "./impact.ts";
import { authorized, type Clock, type PolicyPort, type PolicyRequest } from "./ports.ts";
import type { Snapshot } from "./snapshot.ts";
import { isRecord } from "./text.ts";
import { EDGE_KINDS, EDGE_RULES, RESOURCE_KINDS, type Attrs, type EdgeKind, type Gap, type GapCode, type Ref, type ResourceKind, type ResourceNode } from "./types.ts";

export { card, type Card } from "./card.ts";

export interface EdgeCard {
  readonly kind: EdgeKind;
  readonly direction: Direction;
  readonly other: Card;
  readonly attrs: Attrs;
  readonly basis: string;
}

/** Every answer states what it rests on. `plane` keeps repository intent from being read as provider state. */
export interface Evidence {
  readonly plane: Snapshot["plane"];
  readonly integration: Snapshot["integration"];
  readonly snapshot: string;
  readonly observedAt: string;
  readonly stale: boolean;
}

export type Result<T> =
  | { readonly status: "ok" | "partial"; readonly data: T; readonly nextCursor: string | null; readonly complete: boolean; readonly gaps: readonly PublicGap[]; readonly evidence: Evidence }
  | { readonly status: "error"; readonly error: { readonly code: ErrorCode } };

export type PublicGap = Pick<Gap, "code" | "kind" | "account" | "zone" | "operation">;

export interface InventoryOptions {
  readonly snapshot: Snapshot;
  readonly profile: string;
  readonly policy: PolicyPort;
  readonly clock: Clock;
  readonly maxAgeMs: number;
  /** Host secret that signs cursors. */
  readonly cursorKey: Uint8Array;
}

export interface PageRequest {
  readonly limit?: number;
  readonly cursor?: string;
}

export const MAX_LIMIT = 100;
export const MAX_SEARCH_TEXT = 64;
export const MAX_TRAVERSE_DEPTH = 16;
const MAX_TRAVERSE_NODES = 1000;
/** Attributes that literal search may match besides the label. All hold names, never values. */
const SEARCHABLE = ["hostname", "pattern", "name", "class_name", "model", "path"] as const;

interface SearchEntry {
  readonly text: string;
  readonly field: string;
  readonly node: ResourceNode;
}

export class Inventory {
  readonly graph: ResourceGraph;
  readonly #options: InventoryOptions;
  readonly #byKind = new Map<ResourceKind, ResourceNode[]>();
  #search: readonly SearchEntry[] | null = null;
  #matches: { key: string; entries: readonly SearchEntry[] } | null = null;
  readonly #observedAt: string;

  constructor(options: InventoryOptions) {
    this.#options = options;
    this.graph = new ResourceGraph(options.snapshot);
    this.#observedAt = options.snapshot.cells.reduce((oldest, { observedAt }) => observedAt < oldest ? observedAt : oldest, options.snapshot.createdAt);
    for (const node of options.snapshot.nodes) {
      const nodes = this.#byKind.get(node.kind);
      if (nodes === undefined) this.#byKind.set(node.kind, [node]);
      else nodes.push(node);
    }
    for (const nodes of this.#byKind.values()) nodes.sort(byLabel);
  }

  async list(request: PageRequest & { readonly kind: ResourceKind; readonly account?: string; readonly parentRef?: Ref }): Promise<Result<readonly Card[]>> {
    const { kind, account, parentRef } = request;
    if (!isKind(kind) || !validPage(request)) return failure("invalid");
    let nodes: readonly ResourceNode[] = this.#byKind.get(kind) ?? [];
    if (parentRef !== undefined) {
      const parent = await this.#resolve(parentRef, "list");
      if (parent === null) return failure("denied");
      const children = new Set(this.graph.edges(parent.ref, "out").map((edge) => edge.to));
      nodes = nodes.filter((node) => children.has(node.ref));
    }
    if (account !== undefined) nodes = nodes.filter((node) => node.account === account);
    return this.#page(nodes, (node) => node, card, "list", request, { op: "list", kind, account, parentRef }, [kind], account);
  }

  async inspect(request: { readonly ref: Ref }): Promise<Result<{ readonly resource: Card; readonly attrs: Attrs; readonly facts: Attrs; readonly edges: readonly EdgeCard[]; readonly missingLinks: readonly { edge: EdgeKind; targetKind: ResourceKind; status: string }[] }>> {
    const node = await this.#resolve(request.ref, "inspect");
    if (node === null) return failure("denied");
    const edges: EdgeCard[] = [];
    let withheld = false;
    for (const direction of ["out", "in"] as const) {
      for (const edge of this.graph.edges(node.ref, direction)) {
        const other = this.graph.node(direction === "out" ? edge.to : edge.from) as ResourceNode;
        if (await this.#may("inspect", other)) {
          edges.push({ kind: edge.kind, direction, other: card(other), attrs: edge.attrs, basis: edge.provenance.operation });
        } else withheld = true;
      }
    }
    const missingLinks = this.#options.snapshot.unresolved
      .filter((item) => item.from === node.ref)
      .map(({ edge, targetKind, status }) => ({ edge, targetKind, status }));
    const gaps = this.#options.snapshot.gaps.filter((gap) => gap.subject === node.ref).map(publicGap);
    if (withheld) gaps.push({ code: "target_hidden", kind: node.kind, account: node.account, zone: node.zone, operation: null });
    // Links into the node come from other reads. If one of them failed, "nothing points here" is not known.
    gaps.push(...this.#open(evidence(this.graph, node, [])), ...containedShortfalls(this.#options.snapshot, node).map(publicShortfall));
    return this.#ok({ resource: card(node), attrs: node.attrs, facts: node.facts, edges, missingLinks }, null, distinct(gaps), gaps.length === 0 && missingLinks.length === 0);
  }

  /** Literal, case-insensitive match. The text is never a pattern, so there is nothing to escape. */
  async search(request: PageRequest & { readonly kinds: readonly ResourceKind[]; readonly text: string; readonly mode?: "prefix" | "contains" }): Promise<Result<readonly (Card & { readonly field: string })[]>> {
    const { kinds, text, mode = "prefix" } = request;
    if (typeof text !== "string" || text === "" || [...text].length > MAX_SEARCH_TEXT || !validPage(request)) return failure("invalid");
    if (!Array.isArray(kinds) || kinds.length === 0 || !kinds.every(isKind) || (mode !== "prefix" && mode !== "contains")) return failure("invalid");
    const needle = text.toLowerCase();
    const wanted = new Set<ResourceKind>(kinds);
    const sortedKinds = [...wanted].sort(compareText);
    const filter = { op: "search", kinds: sortedKinds, text: needle, mode };
    const key = digestOf(filter);
    if (this.#matches?.key !== key) {
      const found = new Map<Ref, SearchEntry>();
      for (const entry of mode === "prefix" ? this.#withPrefix(needle) : this.#index()) {
        if (!wanted.has(entry.node.kind) || (mode === "contains" && !entry.text.includes(needle)) || found.has(entry.node.ref)) continue;
        found.set(entry.node.ref, entry);
      }
      // Cache ordering only. Every page still checks the current authorization of its candidates.
      this.#matches = { key, entries: [...found.values()].sort((a, b) => byLabel(a.node, b.node)) };
    }
    return this.#page(this.#matches.entries, (entry) => entry.node, ({ node, field }) => ({ ...card(node), field }), "search", request, filter, sortedKinds);
  }

  async traverse(request: {
    readonly ref: Ref;
    readonly direction: Direction;
    readonly edges?: readonly EdgeKind[];
    readonly maxDepth?: number;
  }): Promise<Result<{ readonly start: Card; readonly visits: readonly { readonly resource: Card; readonly depth: number; readonly via: readonly EdgeKind[] }[] }>> {
    const { ref, direction, edges, maxDepth = MAX_TRAVERSE_DEPTH } = request;
    if ((direction !== "out" && direction !== "in") || !Number.isInteger(maxDepth) || maxDepth < 1 || maxDepth > MAX_TRAVERSE_DEPTH) return failure("invalid");
    if (edges !== undefined && (!Array.isArray(edges) || !edges.every((kind) => (EDGE_KINDS as readonly unknown[]).includes(kind)))) return failure("invalid");
    const start = await this.#resolve(ref, "traverse");
    if (start === null) return failure("denied");
    const follow = (kind: EdgeKind): boolean => (edges === undefined ? EDGE_RULES[kind].dependency === "forward" : edges.includes(kind));
    const { policy, profile, snapshot } = this.#options;
    const keyOf = (kind: ResourceKind, account: string, zone: string | null, subject: Ref | null): string => JSON.stringify([kind, account, zone, subject]);
    const decisions = new Map<string, boolean>([[keyOf(start.kind, start.account, start.zone, start.ref), true]]);
    let limited = false;
    let withheld = false;
    const check = async (kind: ResourceKind, account: string, zone: string | null, subject: Ref | null): Promise<boolean> => {
      const key = keyOf(kind, account, zone, subject);
      const known = decisions.get(key);
      if (known !== undefined) return known;
      if (decisions.size >= MAX_TRAVERSE_NODES + 1) {
        limited = true;
        return false;
      }
      const allow = await authorized(policy, { project: snapshot.project, profile, action: "traverse", operation: null, kind, account, zone, ref: subject });
      decisions.set(key, allow);
      if (!allow) withheld = true;
      return allow;
    };
    const walk = await this.graph.traverseWithPolicy(
      ref,
      { direction, follow: (edge) => follow(edge.kind), maxDepth, maxNodes: MAX_TRAVERSE_NODES },
      (node) => check(node.kind, node.account, node.zone, node.ref),
      MAX_TRAVERSE_NODES + 1, // The root has already been checked.
    );
    const gaps: PublicGap[] = [];
    if (!walk.truncated) {
      const missing = direction === "in" ? evidence(this.graph, start, walk.visits, edges === undefined ? {} : { edges: new Set(edges) }) :
        [start, ...walk.visits.map(({ node }) => node)].flatMap((node) => this.graph.unresolvedFrom(node.ref).filter((item) => follow(item.edge)).map((item): MissingEvidence =>
          ({ kind: item.targetKind, account: node.account, zone: node.zone, reason: item.status, operation: null, subject: node.ref })));
      for (const item of missing) {
        const node = item.subject === null ? undefined : this.graph.node(item.subject);
        // A coverage check can name a different kind from the resource that owns it. Both scopes must be visible.
        if (node !== undefined && !(await check(node.kind, node.account, node.zone, node.ref))) {
          if (limited) break;
          continue;
        }
        if (await check(item.kind, item.account, item.zone, item.subject)) gaps.push(...this.#open([item]));
        if (limited) break;
      }
    }
    if (withheld || walk.withheld) gaps.push({ code: "target_hidden", kind: start.kind, account: start.account, zone: null, operation: null });
    if (limited || walk.truncated) gaps.push({ code: "page_limit", kind: start.kind, account: start.account, zone: null, operation: null });
    const visits = walk.visits.map((visit) => ({ resource: card(visit.node), depth: visit.depth, via: visit.path.map((edge) => edge.kind) }));
    return this.#ok({ start: card(start), visits }, null, distinct(gaps), gaps.length === 0);
  }

  /** Same answer for an unknown ref, a malformed one and a denied one, so a caller cannot probe for foreign resources. */
  async #resolve(ref: unknown, action: PolicyRequest["action"]): Promise<ResourceNode | null> {
    const node = isRef(ref) ? this.graph.node(ref) : undefined;
    return node !== undefined && (await this.#may(action, node)) ? node : null;
  }

  async #may(action: PolicyRequest["action"], node: ResourceNode): Promise<boolean> {
    const { policy, profile, snapshot } = this.#options;
    return authorized(policy, { project: snapshot.project, profile, action, operation: null, kind: node.kind, account: node.account, zone: node.zone, ref: node.ref });
  }

  #index(): readonly SearchEntry[] {
    if (this.#search === null) {
      const entries: SearchEntry[] = [];
      for (const node of this.graph.nodes()) {
        entries.push({ text: node.label.toLowerCase(), field: "label", node });
        for (const field of SEARCHABLE) {
          const value = node.attrs[field];
          if (typeof value === "string" && value !== node.label) entries.push({ text: value.toLowerCase(), field, node });
        }
      }
      entries.sort((a, b) => compareText(a.text, b.text) || compareText(a.node.ref, b.node.ref) || compareText(a.field, b.field));
      this.#search = entries;
    }
    return this.#search;
  }

  *#withPrefix(prefix: string): Iterable<SearchEntry> {
    const entries = this.#index();
    let low = 0;
    let high = entries.length;
    while (low < high) {
      const middle = (low + high) >>> 1;
      if ((entries[middle] as SearchEntry).text < prefix) low = middle + 1;
      else high = middle;
    }
    for (let index = low; index < entries.length && (entries[index] as SearchEntry).text.startsWith(prefix); index += 1) yield entries[index] as SearchEntry;
  }

  #open(missing: readonly MissingEvidence[]): readonly PublicGap[] {
    return missing.map(({ reason, kind, account, zone, operation }): PublicGap => ({ code: codeOf(reason), kind, account, zone, operation }));
  }

  async #gapsFor(action: "list" | "search", kinds: readonly ResourceKind[], account?: string): Promise<{ gaps: PublicGap[]; complete: boolean }> {
    const { snapshot, policy, profile } = this.#options;
    const allowed = (kind: ResourceKind, account: string, zone: string | null, ref: Ref | null): Promise<boolean> =>
      authorized(policy, { project: snapshot.project, profile, action, kind, account, zone, ref, operation: null });
    const wanted = snapshot.accounts.map((item) => item.alias).filter((alias) => account === undefined || alias === account);
    const visible = new Set<string>();
    const gaps: PublicGap[] = [];
    let complete = wanted.length > 0;
    for (const kind of kinds) for (const alias of wanted) {
      if (!(await allowed(kind, alias, null, null))) {
        complete = false;
        continue;
      }
      visible.add(`${kind}/${alias}`);
      for (const item of shortfalls(snapshot, kind, alias)) {
        complete = false;
        if ((item.state === "not_attempted" || isBlindSpot(item.state)) && await allowed(kind, alias, item.zone, item.subject)) gaps.push(publicShortfall(item));
      }
    }
    for (const gap of snapshot.gaps) if (visible.has(`${gap.kind}/${gap.account}`) && await allowed(gap.kind, gap.account, gap.zone, gap.subject)) {
      gaps.push(publicGap(gap));
    }
    return { gaps: distinct(gaps), complete };
  }

  async #page<Item, T>(items: readonly Item[], nodeOf: (item: Item) => ResourceNode, project: (item: Item) => T,
    action: "list" | "search", request: PageRequest, filter: Record<string, unknown>, kinds: readonly ResourceKind[], account?: string): Promise<Result<readonly T[]>> {
    const limit = request.limit ?? MAX_LIMIT;
    // The cursor is bound to this snapshot, project, profile and filter, so it cannot be replayed elsewhere.
    const binding = digestOf([this.#options.snapshot.digest, this.#options.snapshot.project, this.#options.profile, filter]);
    let start = 0;
    if (request.cursor !== undefined) {
      const after = this.#openCursor(request.cursor, binding);
      if (after === null) return failure("invalid");
      let end = items.length;
      while (start < end) {
        const mid = (start + end) >>> 1;
        if (compareText(sortKey(nodeOf(items[mid]!)), after) <= 0) start = mid + 1;
        else end = mid;
      }
    }
    const page: T[] = [];
    let last: string | null = null;
    let next: string | null = null;
    for (let index = start; index < items.length; index += 1) {
      const item = items[index]!;
      const node = nodeOf(item);
      if (!(await this.#may(action, node))) continue;
      if (page.length === limit) {
        next = this.#sealCursor(last!, binding);
        break;
      }
      last = sortKey(node);
      page.push(project(item));
    }
    const { gaps, complete } = await this.#gapsFor(action, kinds, account);
    return this.#ok(page, next, gaps, complete);
  }

  #ok<T>(data: T, nextCursor: string | null, gaps: readonly PublicGap[], complete: boolean): Result<T> {
    const { snapshot, clock, maxAgeMs } = this.#options;
    // The oldest reading decides, since an answer is only as fresh as its weakest input.
    const observedAt = this.#observedAt;
    const age = clock.now() - Date.parse(observedAt);
    const stale = !(age >= 0 && age <= maxAgeMs);
    return {
      status: complete && !stale ? "ok" : "partial",
      data,
      nextCursor,
      complete,
      gaps,
      evidence: { plane: snapshot.plane, integration: snapshot.integration, snapshot: snapshot.digest, observedAt, stale },
    };
  }

  #sealCursor(after: string, binding: string): string {
    const body = Buffer.from(JSON.stringify({ after }), "utf8").toString("base64url");
    return `${body}.${this.#sign(body, binding)}`;
  }

  #openCursor(cursor: unknown, binding: string): string | null {
    if (typeof cursor !== "string" || cursor.length > 4096) return null;
    const [body = "", signature = "", ...rest] = cursor.split(".");
    const expected = Buffer.from(this.#sign(body, binding));
    const given = Buffer.from(signature);
    if (rest.length > 0 || given.length !== expected.length || !timingSafeEqual(given, expected)) return null;
    const value: unknown = JSON.parse(Buffer.from(body, "base64url").toString("utf8"));
    return isRecord(value) && typeof value["after"] === "string" ? value["after"] : null;
  }

  #sign(body: string, binding: string): string {
    return createHmac("sha256", this.#options.cursorKey).update(`${binding}\u0000${body}`).digest("base64url");
  }
}

function publicGap({ code, kind, account, zone, operation }: Gap): PublicGap {
  return { code, kind, account, zone, operation };
}

function publicShortfall({ kind, account, zone, operation, state }: Shortfall): PublicGap {
  return { code: state === "not_attempted" ? "not_attempted" : state === "denied" || state === "unsupported" ? state : isBlindSpot(state) ? "unsupported" : "unavailable", kind, account, zone, operation };
}

function codeOf(reason: MissingEvidence["reason"]): GapCode {
  return reason === "missing" || reason === "hidden" || reason === "unknown" || reason === "ambiguous" ? GAP_FOR_STATUS[reason] : reason;
}

function distinct(gaps: readonly PublicGap[]): PublicGap[] {
  return [...new Map(gaps.map((gap) => [JSON.stringify([gap.code, gap.kind, gap.account, gap.zone, gap.operation]), gap])).values()];
}

function sortKey(node: ResourceNode): string {
  return `${node.label}\u0000${node.ref}`;
}

function byLabel(a: ResourceNode, b: ResourceNode): number {
  return compareText(sortKey(a), sortKey(b));
}

function isKind(value: unknown): value is ResourceKind {
  return (RESOURCE_KINDS as readonly unknown[]).includes(value);
}

function validPage({ limit }: PageRequest): boolean {
  return limit === undefined || (Number.isInteger(limit) && limit >= 1 && limit <= MAX_LIMIT);
}

function failure(code: ErrorCode): { readonly status: "error"; readonly error: { readonly code: ErrorCode } } {
  return { status: "error", error: { code } };
}
