import { hasShape, tooDeep } from "./shapes.ts";
import { canonicalJson, sha256 } from "./canonical.ts";
import { cellId, GraphBuilder, type NodeInput } from "./builder.ts";
import { hasBlindSpot } from "./coverage.ts";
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
  readonly #unconfirmed = new Set<string>();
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

  /** Counts a record outside the grant for the operator. The answer does not say that it exists. */
  withhold(): void {
    this.#withheld += 1;
  }

  /** `item` is the provider record behind the node. A field of the wrong type leaves a gap, so drift does not call it a change. */
  add(place: Place, id: OperationId, cell: string, node: Pick<NodeInput, "kind" | "id" | "label" | "names" | "attrs" | "facts">, item?: Record<string, unknown>): Ref {
    const ref = this.builder.addNode({
      ...node,
      env: place.zone === undefined ? place.account.env : zoneEnv(place.account, place.zone),
      account: place.account.alias,
      zone: place.zone?.alias ?? null,
      identity: "provider",
      cell,
      provenance: this.provenance(id),
    });
    if (item !== undefined && !hasShape(id, item)) this.gap("malformed", node.kind, place, id, ref);
    return ref;
  }

  link(from: Ref, edge: EdgeKind, to: Ref, id: OperationId, attrs?: Attrs): void {
    this.builder.addEdge(from, edge, to, this.provenance(id), attrs);
  }

  refer(from: Ref, edge: EdgeKind, place: Place, target: { kind: ResourceKind; by: "id" | "name"; value: string }, id: OperationId, attrs?: Attrs, ifNotFound?: "unknown"): void {
    this.builder.refer({
      from,
      edge,
      target: { ...target, account: place.account.alias, zone: place.zone?.alias ?? null },
      provenance: this.provenance(id),
      ...(attrs === undefined ? {} : { attrs }),
      ...(ifNotFound === undefined ? {} : { ifNotFound }),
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
  gateOpen(id: OperationId, place: Place, subject: string | null): boolean {
    const { gate, status } = operation(id);
    if (status === "not_used") return false;
    if (gate === undefined) return true;
    const approvals = this.scope.approvals ?? {};
    switch (gate) {
      case "unconfirmed_permission":
      case "not_registered":
        return approvals.confirmedOperations?.includes(id) ?? false;
      case "schema_approval":
        return subject !== null && (approvals.d1Schema?.includes(subject) ?? false);
      case "key_approval":
        return subject !== null && (approvals.kvKeys?.includes(subject) ?? false);
      case "source_approval":
        return subject !== null && (approvals.workerSource ?? []).some((name) => this.#approves(name, place, subject));
      case "prefix_approval":
        return subject !== null && Object.keys(approvals.r2Prefixes ?? {}).some((name) => this.#approves(name, place, subject));
      default:
        return false;
    }
  }

  /** Is an optional read confirmed? If not, one gap for the account says so, and not one for each resource. */
  confirmed(id: OperationId, place: Place): boolean {
    if (this.gateOpen(id, place, null)) return true;
    const key = `${id}|${place.account.alias}`;
    if (!this.#unconfirmed.has(key)) this.gap(gateCode(id), operation(id).kind, place, id);
    this.#unconfirmed.add(key);
    return false;
  }

  /** Approved prefixes of one bucket. */
  prefixes(place: Place, bucket: string): readonly string[] {
    return Object.entries(this.scope.approvals?.r2Prefixes ?? {}).flatMap(([name, prefixes]) => (this.#approves(name, place, bucket) ? prefixes : []));
  }

  /** Two accounts can use the same bucket or Worker name. With more than one granted, the approval must say `alias/name`. */
  #approves(approval: string, place: Place, name: string): boolean {
    return approval === `${place.account.alias}/${name}` || (this.scope.accounts.length === 1 && approval === name);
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

    if (!this.gateOpen(id, place, null)) return finish("blocked", "none", [], gateCode(id));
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
    options: { path?: Readonly<Record<string, string>>; query?: Readonly<Record<string, string | number>>; subject?: Ref; gateSubject?: string; kind?: ResourceKind; onlyOf?: "array"; cell?: true } = {},
  ): Promise<Record<string, unknown> | null> {
    const kind = options.kind ?? operation(id).kind;
    const subject = options.subject ?? null;
    // With `cell`, the object is the whole collection, so its failure must show in the coverage as well.
    const refuse = (code: GapCode, state: CellState): null => {
      this.gap(code, kind, place, id, subject);
      if (options.cell === true) this.targetedCell(id, place, state);
      return null;
    };
    if (!this.gateOpen(id, place, options.gateSubject ?? null)) return refuse(gateCode(id), "blocked");
    if (!(await this.#allowed(id, kind, place, subject))) return refuse("denied", "denied");
    const response = await this.#call(id, place, options.path ?? {}, options.query ?? {});
    if (!response.ok) return refuse(response.code, response.code === "denied" ? "denied" : response.code === "unsupported" || response.code === "not_entitled" ? "unsupported" : "failed");
    // D1 answers with one entry per statement. More than one means that something else ran as well.
    const { result } = response;
    const item: unknown = options.onlyOf === "array" ? (Array.isArray(result) && result.length === 1 ? result[0] : null) : result;
    if (!isRecord(item) || !hasShape(id, item)) return refuse("malformed", "failed");
    if (options.cell === true) this.targetedCell(id, place);
    return item;
  }

  /** Coverage of one object read by id. `single` records it when asked to; a caller may correct the state afterwards. */
  targetedCell(id: OperationId, place: Place, state: CellState = "complete"): string {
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
      state,
      basis: state === "complete" ? "targeted" : "none",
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
      return !hasBlindSpot(kind) && relevant.every((cell) => cell.state === "complete") ? "missing" : "unknown";
    });
    return sealSnapshot({
      project: this.scope.project,
      plane: "observed",
      integration: this.#options.integration,
      createdAt: this.#time(),
      scopeDigest: scopeDigest(this.scope),
      policyRevision: this.scope.policyRevision,
      accounts: this.scope.accounts.map((item) => ({ alias: item.alias, env: item.env, zones: item.zones.map((zone) => zone.alias), zoneEnvs: item.zones.map((zone) => zoneEnv(item, zone)) })),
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
    if (!this.gateOpen(targeted.operation, place, null)) return finish("blocked", "none", [], gateCode(targeted.operation));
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
    const conflicts = new Set<string>();
    let cursor: string | null = null;
    let expected: number | null = null;
    let expectedPages: number | null = null;
    let damaged: GapCode | undefined;
    const stop = (code: GapCode): { state: CellState; basis: "none"; code: GapCode } => ({
      state: collected.size > 0 ? "partial" : code === "denied" ? "denied" : code === "unsupported" || code === "not_entitled" ? "unsupported" : "failed",
      basis: "none",
      code,
    });

    for (let page = 1; ; page += 1) {
      if (page > maxPages) return stop("page_limit");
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

      if (paging === "page" && info.page !== undefined && info.page !== page) return stop("count_mismatch");
      const hashes: string[] = [];
      for (const item of items) {
        const itemId = isRecord(item) ? request.idOf(item) : null;
        if (!isRecord(item) || itemId === null) {
          damaged ??= "malformed";
          continue;
        }
        const text = sha256(canonicalJson(item));
        hashes.push(text);
        if (conflicts.has(itemId)) continue;
        const seen = collected.get(itemId);
        if (seen === undefined) {
          if (collected.size + conflicts.size >= maxItems) return stop("page_limit");
          collected.set(itemId, { item, text });
        } else if (seen.text !== text) {
          // Neither version proves what was present. Seeing either one again does not resolve the conflict.
          collected.delete(itemId);
          conflicts.add(itemId);
          damaged = "conflict";
        }
      }
      // The same page twice means the provider is not advancing. Stop before the loop burns the budget.
      if (items.length > 0) {
        const signature = hashes.sort().join();
        if (paging !== "none" && pages.has(signature)) return stop("cursor_loop");
        pages.add(signature);
      }

      const total = info.totalCount;
      if (typeof total === "number") {
        if (!Number.isSafeInteger(total) || total < 0 || (expected !== null && expected !== total)) damaged ??= "count_mismatch";
        expected ??= total;
      }
      // Some providers use zero as their unknown page count. It provides no stopping evidence.
      if (paging === "page" && info.totalPages !== undefined && info.totalPages !== 0) {
        const count = info.totalPages;
        if (!Number.isSafeInteger(count) || count < 0 || (expectedPages !== null && expectedPages !== count)) damaged ??= "count_mismatch";
        else expectedPages ??= count;
      }
      // A cursor of another type cannot be followed, and it is not an end mark either.
      if (info.cursor != null && typeof info.cursor !== "string") return stop("malformed");
      const next = info.cursor != null && info.cursor !== "" ? info.cursor : null;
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
        if (expectedPages !== null || expected !== null) {
          // Raw row counts include repeat observations from overlapping pages.
          const more = expectedPages !== null ? page < expectedPages : expected !== null && collected.size + conflicts.size < expected;
          if (items.length > 0 && more) continue;
          if (expectedPages !== null && page < expectedPages) damaged ??= "count_mismatch";
          basis = "total_count";
        } else {
          // Without a stated page size a short page may be the provider's own limit, so only an empty page ends the list.
          const size = typeof info.perPage === "number" && info.perPage > 0 ? Math.min(info.perPage, perPage) : 1;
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
      if (!response.ok) return response;
      this.#bytes += response.bytes;
      // An empty result reads as malformed at every caller.
      return tooDeep(response.result) ? { ...response, result: null } : response;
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
  return gate === "unconfirmed_permission" || gate === "not_registered" ? "permission_unconfirmed" : "approval_required";
}
