import { canonicalJson, sha256 } from "./canonical.ts";
import { cellId, GraphBuilder, type NodeInput } from "./builder.ts";
import { InventoryError } from "./errors.ts";
import { operation, type OperationId } from "./operations.ts";
import { authorized, type Clock, type PageInfo, type PolicyPort, type ProviderPort, type ProviderResponse } from "./ports.ts";
import { allowedIds, assertScope, filterDigest, isAllowed, scopeDigest, zoneEnv, type AccountGrant, type Scope, type ZoneGrant } from "./scope.ts";
import { sealSnapshot, type Snapshot } from "./snapshot.ts";
import { isRecord } from "./text.ts";
import type { Attrs, CellState, CoverageCell, EdgeKind, Gap, GapCode, Integration, Provenance, Ref, ResourceKind } from "./types.ts";

export interface ScanLimits {
  readonly perPage: number;
  readonly maxPages: number;
  readonly maxItems: number;
  readonly deadlineMs: number;
}
export const DEFAULT_LIMITS: ScanLimits = { perPage: 100, maxPages: 500, maxItems: 100_000, deadlineMs: 600_000 };

export interface ScanOptions {
  readonly scope: Scope;
  readonly provider: ProviderPort;
  readonly policy: PolicyPort;
  readonly clock: Clock;
  readonly integration: Integration;
  readonly limits?: Partial<ScanLimits>;
}

export interface Place {
  readonly account: AccountGrant;
  readonly zone?: ZoneGrant;
}

export interface Enumeration {
  readonly items: readonly Record<string, unknown>[];
  readonly state: CellState;
  readonly cell: string;
}

export interface EnumerateRequest {
  readonly operation: OperationId;
  readonly place: Place;
  readonly parent?: Ref;
  readonly path?: Readonly<Record<string, string>>;
  readonly query?: Readonly<Record<string, string | number>>;
  /** Kind the cell enumerates, when it differs from the operation's own. */
  readonly kind?: ResourceKind;
  /** Provider id of one item, or null when the record is unusable. Used to dedupe and to apply the allow-list. */
  readonly idOf: (item: Record<string, unknown>) => string | null;
  /** Unwraps envelopes that nest the array, such as `{ items: [...] }`. */
  readonly itemsIn?: string;
  /** Targeted operation used instead of listing when the account is shared. */
  readonly targeted?: {
    readonly operation: OperationId;
    readonly param: string;
    /** Field to fill with the requested id when the provider does not repeat it. */
    readonly inject?: string;
  };
}

export interface ScanStats {
  readonly calls: number;
  readonly bytes: number;
  readonly pages: number;
}

/** Counts for the operator only. They describe data outside the scope, so they never enter a snapshot or a result. */
export interface OperatorNotes {
  readonly withheld: number;
}

export type Adapter = (scan: Scan) => Promise<void>;

const ACCOUNT_SCOPED = [
  "worker", "pages_project", "domain", "d1_database", "r2_bucket", "kv_namespace", "queue", "durable_object_namespace", "ai_service", "workflow", "container",
  "security_policy",
] as const;
const ZONE_SCOPED = ["route", "domain", "dns_record", "security_policy"] as const;

/** One authorized pass over the granted accounts. Adapters read through it and never see the provider port. */
export class Scan {
  readonly scope: Scope;
  readonly builder: GraphBuilder;
  readonly #options: ScanOptions;
  readonly #limits: ScanLimits;
  readonly #cells = new Map<string, CoverageCell>();
  readonly #gaps: Gap[] = [];
  readonly #started: number;
  #calls = 0;
  #bytes = 0;
  #pages = 0;
  #withheld = 0;

  constructor(options: ScanOptions) {
    assertScope(options.scope);
    this.#options = options;
    this.#limits = { ...DEFAULT_LIMITS, ...options.limits };
    this.scope = options.scope;
    this.builder = new GraphBuilder(options.scope.project);
    this.#started = options.clock.now();
  }

  get stats(): ScanStats {
    return { calls: this.#calls, bytes: this.#bytes, pages: this.#pages };
  }

  get operatorNotes(): OperatorNotes {
    return { withheld: this.#withheld };
  }

  provenance(id: OperationId): Provenance {
    return { source: "provider", operation: id, observedAt: this.#time() };
  }

  derived(rule: string): Provenance {
    return { source: "derived", operation: rule, observedAt: this.#time() };
  }

  gap(code: GapCode, kind: ResourceKind, place: Place, id: OperationId | null, subject: Ref | null = null): void {
    this.#gaps.push({ code, kind, account: place.account.alias, zone: place.zone?.alias ?? null, subject, operation: id });
  }

  add(place: Place, id: OperationId, cell: string, node: Pick<NodeInput, "kind" | "id" | "label" | "names" | "attrs" | "facts">): Ref {
    return this.builder.addNode({
      ...node,
      env: place.zone === undefined ? place.account.env : zoneEnv(place.account, place.zone),
      account: place.account.alias,
      zone: place.zone?.alias ?? null,
      identity: "provider",
      cell,
      provenance: this.provenance(id),
    });
  }

  link(from: Ref, edge: EdgeKind, to: Ref, id: OperationId, attrs?: Attrs): void {
    this.builder.addEdge(from, edge, to, this.provenance(id), attrs);
  }

  refer(from: Ref, edge: EdgeKind, place: Place, target: { kind: ResourceKind; by: "id" | "name"; value: string }, id: OperationId, attrs?: Attrs): void {
    this.builder.refer({
      from,
      edge,
      target: { ...target, account: place.account.alias },
      provenance: this.provenance(id),
      ...(attrs === undefined ? {} : { attrs }),
    });
  }

  placement(owner: Ref, place: Place, type: string, value: string | null, id: OperationId): void {
    if (value === null) return;
    const ref = this.builder.addNode({
      kind: "placement",
      env: place.account.env,
      account: place.account.alias,
      identity: "derived",
      id: `${type}:${value}`,
      label: `${type}:${value}`,
      attrs: { type, value },
      cell: "placement",
      provenance: this.derived("placement"),
    });
    this.link(owner, "placed_in", ref, id);
  }

  /** Is this operation open for the subject? Gated rows need a specific approval from the host. */
  gateOpen(id: OperationId, subject: string | null): boolean {
    const { gate, status } = operation(id);
    if (status === "not_used") return false;
    if (gate === undefined) return true;
    const approvals = this.scope.approvals ?? {};
    switch (gate) {
      case "unconfirmed_permission":
        return approvals.confirmedOperations?.includes(id) ?? false;
      case "schema_approval":
        return subject !== null && (approvals.d1Schema?.includes(subject) ?? false);
      case "key_approval":
        return subject !== null && (approvals.kvKeys?.includes(subject) ?? false);
      case "source_approval":
        return subject !== null && (approvals.workerSource?.includes(subject) ?? false);
      case "prefix_approval":
        return subject !== null && approvals.r2Prefixes !== undefined && Object.hasOwn(approvals.r2Prefixes, subject);
      default:
        return false;
    }
  }

  /** Read every page of a collection, or the allow-listed items one at a time, and record what that proves. */
  async enumerate(request: EnumerateRequest): Promise<Enumeration> {
    const { place, operation: id } = request;
    const kind = request.kind ?? operation(id).kind;
    const parent = request.parent ?? null;
    const zone = place.zone?.alias ?? null;
    const cell = cellId({ kind, account: place.account.alias, zone, parent, operation: id });
    const finish = (state: CellState, basis: CoverageCell["basis"], items: Record<string, unknown>[], code?: GapCode): Enumeration => {
      if (code !== undefined) this.gap(code, kind, place, id, parent);
      this.#cells.set(cell, {
        id: cell,
        kind,
        account: place.account.alias,
        zone,
        parent,
        operation: id,
        state,
        basis,
        filter: filterDigest(place.account, kind),
        observedAt: this.#time(),
      });
      return { items, state, cell };
    };

    // Children of an authorized parent (`parent` set) and zone collections are already bound to the grant.
    const bound = parent !== null || place.zone !== undefined;
    if (place.account.isolation === "shared" && !bound) return this.#targeted(request, kind, finish);

    if (!this.gateOpen(id, null)) return finish("blocked", "none", [], gateCode(id));
    if (!(await this.#allowed(id, kind, place, parent))) return finish("denied", "none", [], "denied");

    const collected = new Map<string, { item: Record<string, unknown>; text: string }>();
    const outcome = await this.#readPages(request, collected);
    const items: Record<string, unknown>[] = [];
    for (const [itemId, { item }] of collected) {
      if (bound || isAllowed(place.account, kind, itemId)) items.push(item);
      else this.#withheld += 1;
    }
    return finish(outcome.state, outcome.basis, items, outcome.code);
  }

  /**
   * Page through a collection whose gate names a subject, such as one approved bucket. The items are summarized by
   * the caller and are not nodes, so no coverage cell is recorded and drift never reasons about them.
   */
  async enumerateGated(request: EnumerateRequest & { readonly parent: Ref }): Promise<Enumeration> {
    const { place, operation: id, parent } = request;
    const kind = operation(id).kind;
    if (!(await this.#allowed(id, kind, place, parent))) {
      this.gap("denied", kind, place, id, parent);
      return { items: [], state: "denied", cell: "" };
    }
    const collected = new Map<string, { item: Record<string, unknown>; text: string }>();
    const outcome = await this.#readPages(request, collected);
    if (outcome.code !== undefined) this.gap(outcome.code, kind, place, id, parent);
    return { items: [...collected.values()].map(({ item }) => item), state: outcome.state, cell: "" };
  }

  /** Read one object. The caller decides what a failure means; the gap is recorded here. */
  async single(
    id: OperationId,
    place: Place,
    options: { path?: Readonly<Record<string, string>>; query?: Readonly<Record<string, string | number>>; subject?: Ref; gateSubject?: string; kind?: ResourceKind; onlyOf?: "array" } = {},
  ): Promise<Record<string, unknown> | null> {
    const kind = options.kind ?? operation(id).kind;
    const subject = options.subject ?? null;
    if (!this.gateOpen(id, options.gateSubject ?? null)) {
      this.gap(gateCode(id), kind, place, id, subject);
      return null;
    }
    if (!(await this.#allowed(id, kind, place, subject))) {
      this.gap("denied", kind, place, id, subject);
      return null;
    }
    const response = await this.#call(id, place, options.path ?? {}, options.query ?? {});
    if (!response.ok) {
      this.gap(response.code, kind, place, id, subject);
      return null;
    }
    // D1 answers with one entry per statement. More than one means that something else ran as well.
    const { result } = response;
    const item: unknown = options.onlyOf === "array" ? (Array.isArray(result) && result.length === 1 ? result[0] : null) : result;
    if (!isRecord(item)) {
      this.gap("malformed", kind, place, id, subject);
      return null;
    }
    return item;
  }

  /** Coverage of one object read by id: seen now, so it is complete. Used after `single` returned the object. */
  targetedCell(id: OperationId, place: Place): string {
    const { kind } = operation(id);
    const zone = place.zone?.alias ?? null;
    const cell = cellId({ kind, account: place.account.alias, zone, parent: null, operation: id });
    this.#cells.set(cell, {
      id: cell,
      kind,
      account: place.account.alias,
      zone,
      parent: null,
      operation: id,
      state: "complete",
      basis: "targeted",
      filter: "all",
      observedAt: this.#time(),
    });
    return cell;
  }

  finish(): Snapshot {
    this.#own();
    const cells = [...this.#cells.values()];
    const graph = this.builder.build((kind, account, value) => {
      const grant = this.scope.accounts.find((item) => item.alias === account);
      if (grant === undefined || !isAllowed(grant, kind, value)) return "hidden";
      const relevant = cells.filter((cell) => cell.kind === kind && cell.account === account && cell.parent === null);
      if (relevant.length === 0) return "unknown";
      return relevant.every((cell) => cell.state === "complete") ? "missing" : "unknown";
    });
    return sealSnapshot({
      project: this.scope.project,
      plane: "observed",
      integration: this.#options.integration,
      createdAt: this.#time(),
      scopeDigest: scopeDigest(this.scope),
      policyRevision: this.scope.policyRevision,
      accounts: this.scope.accounts.map((item) => ({ alias: item.alias, zones: item.zones.map((zone) => zone.alias) })),
      nodes: graph.nodes,
      edges: graph.edges,
      unresolved: graph.unresolved,
      cells,
      gaps: [...this.#gaps, ...graph.gaps],
    });
  }

  /** The scope of the path a resource was read under is its owner, so this edge needs no field from the provider. */
  #own(): void {
    const proof = this.derived("path_scope");
    for (const { alias, zones } of this.scope.accounts) {
      const [account] = this.builder.ofKind("account", alias, null);
      for (const kind of ACCOUNT_SCOPED) for (const ref of this.builder.ofKind(kind, alias, null)) if (account !== undefined) this.builder.addEdge(account, "owns", ref, proof);
      for (const zone of zones) {
        const [owner] = this.builder.ofKind("zone", alias, zone.alias);
        for (const kind of ZONE_SCOPED) for (const ref of this.builder.ofKind(kind, alias, zone.alias)) if (owner !== undefined) this.builder.addEdge(owner, "owns", ref, proof);
      }
    }
  }

  async #targeted(
    request: EnumerateRequest,
    kind: ResourceKind,
    finish: (state: CellState, basis: CoverageCell["basis"], items: Record<string, unknown>[], code?: GapCode) => Enumeration,
  ): Promise<Enumeration> {
    const ids = allowedIds(request.place.account, kind) ?? [];
    const { targeted, place } = request;
    // No way to read a single item, so the only alternative would show other tenants. Say so instead.
    if (targeted === undefined || ids.length === 0) return finish("blocked", "none", [], "listing_blocked");
    if (!this.gateOpen(targeted.operation, null)) return finish("blocked", "none", [], gateCode(targeted.operation));
    const items: Record<string, unknown>[] = [];
    let failed = 0;
    for (const id of ids) {
      if (!(await this.#allowed(targeted.operation, kind, place, null))) return finish("denied", "none", items, "denied");
      const response = await this.#call(targeted.operation, place, { [targeted.param]: id }, {});
      // A confirmed 404 is an answer about this id. Every other failure leaves it unknown.
      if (!response.ok && response.code === "not_found") continue;
      const item = !response.ok || !isRecord(response.result) ? null : targeted.inject === undefined ? response.result : { ...response.result, [targeted.inject]: id };
      if (!response.ok || item === null || request.idOf(item) !== id) {
        failed += 1;
        this.gap(response.ok ? "malformed" : response.code, kind, place, targeted.operation);
        continue;
      }
      items.push(item);
    }
    return finish(failed === 0 ? "complete" : items.length > 0 ? "partial" : "failed", "targeted", items);
  }

  async #readPages(
    request: EnumerateRequest,
    collected: Map<string, { item: Record<string, unknown>; text: string }>,
  ): Promise<{ state: CellState; basis: CoverageCell["basis"]; code?: GapCode }> {
    const { operation: id, place } = request;
    const { paging } = operation(id);
    const { perPage, maxPages, maxItems } = this.#limits;
    const cursors = new Set<string>();
    const pages = new Set<string>();
    let cursor: string | null = null;
    let expected: number | null = null;
    let raw = 0;
    let damaged: GapCode | undefined;
    const stop = (code: GapCode): { state: CellState; basis: "none"; code: GapCode } => ({
      state: collected.size > 0 ? "partial" : code === "denied" ? "denied" : code === "unsupported" || code === "not_entitled" ? "unsupported" : "failed",
      basis: "none",
      code,
    });

    for (let page = 1; ; page += 1) {
      if (page > maxPages || collected.size > maxItems) return stop("page_limit");
      const query: Record<string, string | number> = { ...request.query };
      if (paging === "page") Object.assign(query, { page, per_page: perPage });
      if (paging === "cursor") Object.assign(query, { [id === "kv.keys" ? "limit" : "per_page"]: perPage }, cursor === null ? {} : { cursor });
      if (paging === "page_token") Object.assign(query, { per_page: perPage }, cursor === null ? {} : { page_token: cursor });
      const response = await this.#call(id, place, request.path ?? {}, query);
      if (!response.ok) return stop(response.code === "not_found" ? "unavailable" : response.code);
      this.#pages += 1;
      const items = itemsOf(response.result, request.itemsIn);
      if (items === null) return stop("malformed");
      const info: PageInfo = response.info ?? {};

      raw += items.length;
      const hashes: string[] = [];
      for (const item of items) {
        const itemId = isRecord(item) ? request.idOf(item) : null;
        if (!isRecord(item) || itemId === null) {
          damaged ??= "malformed";
          continue;
        }
        const text = sha256(canonicalJson(item));
        hashes.push(text);
        const seen = collected.get(itemId);
        if (seen === undefined) collected.set(itemId, { item, text });
        else if (seen.text !== text) damaged ??= "conflict";
      }
      // The same page twice means the provider is not advancing. Stop before the loop burns the budget.
      if (items.length > 0) {
        const signature = hashes.join();
        if (paging !== "none" && pages.has(signature)) return stop("cursor_loop");
        pages.add(signature);
      }

      const total = info.totalCount;
      if (typeof total === "number") {
        if (expected !== null && expected !== total) damaged ??= "count_mismatch";
        expected ??= total;
      }
      const next = typeof info.cursor === "string" && info.cursor !== "" ? info.cursor : null;
      let basis: CoverageCell["basis"];
      if (paging === "cursor" || paging === "page_token") {
        if (next !== null) {
          if (cursors.has(next)) return stop("cursor_loop");
          cursors.add(next);
          cursor = next;
          continue;
        }
        basis = "end_cursor";
      } else if (paging === "page") {
        const size = typeof info.perPage === "number" && info.perPage > 0 ? Math.min(info.perPage, perPage) : perPage;
        if (expected !== null) {
          if (items.length > 0 && raw < expected) continue;
          basis = "total_count";
        } else if (typeof info.totalPages === "number") {
          if (page < info.totalPages) continue;
          basis = "total_count";
        } else {
          if (items.length >= size) continue;
          basis = "short_page";
        }
      } else {
        // An unpaged endpoint that hints at more data has not been read completely.
        if (next !== null || (typeof info.totalPages === "number" && info.totalPages > 1)) return stop("page_limit");
        basis = "unpaged";
      }
      if (damaged === undefined && expected !== null && collected.size !== expected) damaged = "count_mismatch";
      if (damaged !== undefined) return { state: collected.size > 0 ? "partial" : "failed", basis: "none", code: damaged };
      return { state: "complete", basis };
    }
  }

  async #allowed(id: OperationId, kind: ResourceKind, place: Place, ref: Ref | null): Promise<boolean> {
    return authorized(this.#options.policy, {
      project: this.scope.project,
      profile: this.scope.profile,
      action: "read",
      operation: id,
      kind,
      account: place.account.alias,
      zone: place.zone?.alias ?? null,
      ref,
    });
  }

  async #call(
    id: OperationId,
    place: Place,
    path: Readonly<Record<string, string>>,
    query: Readonly<Record<string, string | number>>,
  ): Promise<ProviderResponse> {
    if (this.#options.clock.now() - this.#started > this.#limits.deadlineMs) return { ok: false, code: "timeout" };
    const { path: template } = operation(id);
    const ids: Record<string, string> = { ...path };
    if (template.startsWith("Z")) {
      if (place.zone === undefined) throw new InventoryError("internal", `${id} needs a zone`);
      ids["zone_id"] = place.zone.id;
    } else {
      ids["account_id"] = place.account.id;
    }
    this.#calls += 1;
    try {
      const response = await this.#options.provider.read({ operation: id, path: ids, query });
      if (response.ok) this.#bytes += response.bytes;
      return response;
    } catch {
      // The message may hold provider text or a credential. Only the fact of the failure is kept.
      return { ok: false, code: "internal" };
    }
  }

  #time(): string {
    return new Date(this.#options.clock.now()).toISOString();
  }
}

export async function runScan(options: ScanOptions, adapters: readonly Adapter[]): Promise<{ snapshot: Snapshot; stats: ScanStats; operatorNotes: OperatorNotes }> {
  const scan = new Scan(options);
  for (const adapter of adapters) await adapter(scan);
  return { snapshot: scan.finish(), stats: scan.stats, operatorNotes: scan.operatorNotes };
}

function itemsOf(result: unknown, field: string | undefined): readonly unknown[] | null {
  const value = field !== undefined && isRecord(result) ? result[field] : result;
  return Array.isArray(value) ? value : null;
}

function gateCode(id: OperationId): GapCode {
  const { gate, status } = operation(id);
  if (status === "not_used") return "unsupported";
  return gate === "unconfirmed_permission" ? "permission_unconfirmed" : "approval_required";
}
