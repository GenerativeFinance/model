/**
 * One identity for a resource across inventory, policy, monitoring, job execution, plans and MCP answers.
 *
 * Three names exist, and none of them can be turned into another without the host's grants:
 * - the handle that a caller holds. The host assigns it (`HostContext`), policy derives it with a secret key, and every
 *   tool answers with it. It is the only name that leaves the connector.
 * - the inventory ref in stored snapshots, bound to the aliases of the scope that was scanned.
 * - the resource key, a digest over the provider's identity. Equal keys mean the same resource, in any project. It is
 *   for the host's own comparisons and never goes to a caller.
 *
 * Labels are not identity. Two resources may share one, so a label is used only where the provider itself refers by
 * name, and only when it is unique.
 */
import { compareText, digestOf } from "./canonical.ts";
import { shortfalls } from "./coverage.ts";
import { InventoryError } from "./errors.ts";
import type { ResourceGraph } from "./graph.ts";
import { dependentsOf } from "./impact.ts";
import { refFor } from "./identity.ts";
import { allowedIds, isAllowed, scopeDigest, zoneEnv, type AccountGrant, type Scope } from "./scope.ts";
import type { AttrValue, Ref, ResourceKind, ResourceNode } from "./types.ts";

/** What the host says about one handle. The same members as `ResourceBinding` in `contracts/v1`. */
export interface HandleBinding {
  readonly ref: string;
  readonly kind: string;
  readonly label: string;
  readonly profile: string;
  readonly env: string;
  readonly accountId: string;
  readonly zoneId: string | null;
  readonly nativeId: string;
  readonly otherIds?: Readonly<Record<string, string>>;
}

/** Session A's kinds, and how this inventory names the same resource. */
export const KIND_MAP = {
  account: ["account"], zone: ["zone"], registration: ["domain", "registrar/"], worker: ["worker"], worker_domain: ["domain"], worker_route: ["route"],
  pages_project: ["pages_project"], d1_database: ["d1_database"], r2_bucket: ["r2_bucket"], kv_namespace: ["kv_namespace"], queue: ["queue"],
  do_namespace: ["durable_object_namespace"], vectorize_index: ["ai_service"], ai_model: ["ai_service", "model/"], ai_gateway: ["ai_service", "gateway/"],
  workflow: ["workflow"], container: ["container"], dns_record: ["dns_record"], zone_ruleset: ["security_policy"], account_ruleset: ["security_policy"],
  access_app: ["security_policy"], access_policy: ["security_policy"], gateway_rule: ["security_policy"], api_operation: ["security_policy"],
} as const satisfies Record<string, readonly [ResourceKind, string?]>;
export type ToolKind = keyof typeof KIND_MAP;
/** Every inventory kind that a caller can hold a handle for. Bindings, versions, builds and deployments belong to one that does. */
export const HANDLED: ReadonlySet<ResourceKind> = new Set(Object.values(KIND_MAP).map(([kind]) => kind));
/** The provider names these by name in some lists and by id in others. A unique label then decides. */
const BY_LABEL: ReadonlySet<string> = new Set(["workflow", "ai_model"]);
/** Operation behind each kind that shares an inventory kind with others, so that coverage is not mixed up. */
export const OPERATION_OF: Partial<Record<ToolKind, string>> = {
  registration: "registrar.list", worker_domain: "workers.domains", vectorize_index: "vectorize.list", ai_model: "ai.models", ai_gateway: "ai_gateway.list",
  zone_ruleset: "rulesets.zone_list", account_ruleset: "rulesets.account_list", access_app: "access.apps", access_policy: "access.policies",
  gateway_rule: "gateway.rules", api_operation: "api_shield.operations",
};
/** Kinds whose identity includes the zone. For any other kind a zone in the binding only says where it was seen. */
export const ZONED: ReadonlySet<string> = new Set(["worker_route", "dns_record", "zone_ruleset", "api_operation"]);
/** Session B's shorter names for some kinds. Policy and inventory must give one resource one key. */
const POLICY_KIND: Readonly<Record<string, string>> = { d1_database: "d1", r2_bucket: "r2", kv_namespace: "kv", zone_ruleset: "ruleset" };

export function isToolKind(kind: string): kind is ToolKind {
  return Object.hasOwn(KIND_MAP, kind);
}

/** Equal to `resourceKey` in `identity/profile.ts` for every kind that policy knows. */
export function resourceKey(binding: Pick<HandleBinding, "kind" | "accountId" | "zoneId" | "nativeId">): string {
  const { accountId: account, nativeId: id } = binding;
  const kind = Object.hasOwn(POLICY_KIND, binding.kind) ? (POLICY_KIND[binding.kind] as string) : binding.kind;
  if (kind === "account" || kind === "zone") return digestOf({ contract: "gefi.cloudflare.scope.v1", account, kind, id });
  return digestOf({ contract: "gefi.cloudflare.resource.v1", account, zone: ZONED.has(binding.kind) ? binding.zoneId : null, kind, id });
}

/**
 * - `matched`: this snapshot holds the resource.
 * - `absent`: every read that would show it was complete, and it was not there.
 * - `unknown`: not seen, and a read was missing or incomplete. Never the same as absent.
 * - `wrong_environment`: the snapshot has it under another environment than the handle claims.
 * - `ambiguous_name`: only a name is known, and several resources carry it.
 * - `not_in_scope`: the account or zone was not granted to the scan.
 * - `kind_unknown`: the inventory has no such kind.
 */
export type LocateStatus = "matched" | "absent" | "unknown" | "wrong_environment" | "ambiguous_name" | "not_in_scope" | "kind_unknown";
export type Located = { readonly status: "matched"; readonly node: ResourceNode } | { readonly status: Exclude<LocateStatus, "matched">; readonly node: null };

/** Finds the resource behind a handle by repeating the derivation of inventory refs, so no provider id is stored. */
export class Locator {
  readonly #graph: ResourceGraph;
  readonly #scope: Scope;
  readonly #accounts: ReadonlyMap<string, AccountGrant>;
  /** False for files, and for a snapshot of other grants: what was not asked for then is not absent now. */
  readonly provesAbsence: boolean;
  #byLabel: ReadonlyMap<string, readonly ResourceNode[]> | null = null;

  constructor(graph: ResourceGraph, scope: Scope) {
    if (graph.snapshot.project !== scope.project) throw new InventoryError("conflict", "snapshot and scope belong to different projects");
    this.#graph = graph;
    this.#scope = scope;
    this.provesAbsence = graph.snapshot.plane === "observed" && graph.snapshot.scopeDigest === scopeDigest(scope);
    this.#accounts = new Map(scope.accounts.map((account) => [account.id, account]));
  }

  locate(binding: HandleBinding): Located {
    const none = (status: Exclude<LocateStatus, "matched">): Located => ({ status, node: null });
    if (!isToolKind(binding.kind)) return none("kind_unknown");
    const [kind, prefix = ""] = KIND_MAP[binding.kind] as readonly [ResourceKind, string?];
    const account = this.#accounts.get(binding.accountId);
    if (account === undefined) return none("not_in_scope");
    const zones = account.zones.filter((zone) => binding.zoneId === null || zone.id === binding.zoneId);
    if (binding.zoneId !== null && zones.length === 0) return none("not_in_scope");
    const operation = OPERATION_OF[binding.kind];
    const places = [{ env: account.env, zone: null as string | null }, ...zones.map((zone) => ({ env: zoneEnv(account, zone), zone: zone.alias }))];
    const found = places.flatMap(({ env, zone }) => {
      const node = this.#graph.node(refFor({ project: this.#scope.project, env, account: account.alias, zone, kind, identity: "provider", id: `${prefix}${binding.nativeId}` }));
      return node === undefined || (operation !== undefined && node.provenance.operation !== operation) ? [] : [node];
    });
    if (found.length === 0 && BY_LABEL.has(binding.kind)) {
      const labelled = (name: string): readonly ResourceNode[] => this.#labelled(kind, account.alias, name).filter((node) => operation === undefined || node.provenance.operation === operation);
      found.push(...labelled(binding.nativeId));
      // The id is not there, but something else now carries the name. It may be a successor, so it is not matched.
      const name = binding.otherIds?.["name"];
      if (found.length === 0 && name !== undefined && labelled(name).length > 0) return none("unknown");
    }
    if (found.length > 1) return none("ambiguous_name");
    const [node] = found;
    if (node !== undefined) return node.env === binding.env ? { status: "matched", node } : none("wrong_environment");
    // Without a zone in the handle, every granted zone would have to be read.
    const zone = ZONED.has(binding.kind) && binding.zoneId !== null ? (zones[0]?.alias ?? null) : null;
    const missing = shortfalls(this.#graph.snapshot, kind, account.alias, { zone, ...(operation === undefined ? {} : { operation }) });
    // In a shared account only the listed ids were read, so nothing is known about any other.
    return none(this.provesAbsence && missing.length === 0 && isAllowed(account, kind, binding.nativeId) ? "absent" : "unknown");
  }

  #labelled(kind: ResourceKind, account: string, label: string): readonly ResourceNode[] {
    const key = (node: Pick<ResourceNode, "kind" | "account" | "label">): string => `${node.kind}\u0000${node.account}\u0000${node.label}`;
    this.#byLabel ??= Map.groupBy([...this.#graph.nodes()].filter((node) => HANDLED.has(node.kind)), key);
    return this.#byLabel.get(key({ kind, account, label })) ?? [];
  }
}

export interface IdentityRow {
  readonly handle: string;
  readonly kind: string;
  readonly profile: string;
  readonly env: string;
  readonly key: string;
  readonly status: LocateStatus;
  readonly inventoryRef: Ref | null;
}

export type IdentityProblemCode =
  /** One handle stands for two resources, so a permission for one reaches the other. */
  | "handle_reused"
  /** Two handles of one profile and environment stand for the same resource, so limits and drift count it twice. */
  | "resource_twice"
  /** One resource is assigned to two environments, so a change in one reaches the other. */
  | "environment_overlap"
  /** Two resources of a kind carry one label. Legal at the provider, and never enough to choose one of them. */
  | "label_shared"
  | Exclude<LocateStatus, "matched">;

export interface IdentityProblem {
  readonly code: IdentityProblemCode;
  readonly handles: readonly string[];
}

/** A report for the host. It holds resource keys and the number of unassigned resources, so it is not for a caller. */
export interface IdentityReport {
  readonly rows: readonly IdentityRow[];
  readonly problems: readonly IdentityProblem[];
  /** Resources in the snapshot that no handle names, by inventory kind. Zero proves nothing while a scan is partial. */
  readonly unassigned: Readonly<Record<string, number>>;
  readonly complete: boolean;
}

const BLOCKING: ReadonlySet<IdentityProblemCode> = new Set(["handle_reused", "resource_twice", "environment_overlap", "wrong_environment", "ambiguous_name"]);
/** True when the handles are unsafe to act on, rather than only incomplete. */
export function isConflict(problem: IdentityProblem): boolean {
  return BLOCKING.has(problem.code);
}

export function identityReport(graph: ResourceGraph, scope: Scope, bindings: readonly HandleBinding[]): IdentityReport {
  const locator = new Locator(graph, scope);
  const rows = bindings.map((binding): IdentityRow => {
    const { status, node } = locator.locate(binding);
    return { handle: binding.ref, kind: binding.kind, profile: binding.profile, env: binding.env, key: resourceKey(binding), status, inventoryRef: node?.ref ?? null };
  }).sort((a, b) => compareText(a.handle, b.handle) || compareText(a.env, b.env) || compareText(a.key, b.key));
  const problems: IdentityProblem[] = [];
  const add = (code: IdentityProblemCode, group: readonly { readonly handle: string }[]): void => {
    problems.push({ code, handles: [...new Set(group.map((row) => row.handle))].sort(compareText) });
  };
  const distinct = (group: readonly IdentityRow[], of: (row: IdentityRow) => string): number => new Set(group.map(of)).size;
  for (const group of Map.groupBy(rows, (row) => row.handle).values()) if (distinct(group, (row) => row.key) > 1) add("handle_reused", group);
  for (const group of Map.groupBy(rows, (row) => row.key).values()) {
    if (distinct(group, (row) => row.env) > 1) add("environment_overlap", group);
    for (const same of Map.groupBy(group, (row) => `${row.profile}\u0000${row.env}`).values()) if (distinct(same, (row) => row.handle) > 1) add("resource_twice", same);
  }
  // Two ids that lead to one resource, such as its id and its name.
  for (const group of Map.groupBy(rows.filter((row) => row.inventoryRef !== null), (row) => `${row.inventoryRef}\u0000${row.profile}`).values()) {
    if (distinct(group, (row) => row.handle) > 1 && distinct(group, (row) => row.key) > 1) add("resource_twice", group);
  }
  const labels = Map.groupBy(bindings, (item) => `${item.kind}\u0000${item.accountId}\u0000${item.profile}\u0000${item.env}\u0000${item.label}`);
  for (const group of labels.values()) if (new Set(group.map(resourceKey)).size > 1) add("label_shared", group.map((item) => ({ handle: item.ref })));
  for (const row of rows) if (row.status !== "matched") add(row.status, [row]);
  problems.sort((a, b) => compareText(a.code, b.code) || compareText(a.handles.join(), b.handles.join()));

  const assigned = new Set(rows.flatMap((row) => row.inventoryRef ?? []));
  const unassigned: Record<string, number> = {};
  for (const node of graph.nodes()) if (HANDLED.has(node.kind) && !assigned.has(node.ref)) unassigned[node.kind] = (unassigned[node.kind] ?? 0) + 1;
  return { rows, problems, unassigned, complete: graph.snapshot.cells.length > 0 && graph.snapshot.cells.every((cell) => cell.state === "complete") };
}

/** Resources that two projects both claim. Accounts and zones may be shared. Anything else is a conflict. */
export function sharedResources(mine: readonly HandleBinding[], theirs: readonly HandleBinding[]): readonly string[] {
  const claimed = new Set(theirs.filter((item) => item.kind !== "account" && item.kind !== "zone").map(resourceKey));
  return [...new Set(mine.filter((item) => claimed.has(resourceKey(item))).map((item) => item.ref))].sort(compareText);
}

/** The shape that session D's plans read. See `Observed` in `plans/plan.ts`. */
export interface PlanResource {
  readonly ref: string;
  readonly kind: string;
  readonly project: string;
  readonly environment: "dev" | "staging" | "prod";
  readonly manager: string;
  readonly region: string | null;
  readonly identity: string;
  readonly revision: number;
  readonly state: Readonly<Record<string, null | boolean | number | string | readonly string[]>>;
  readonly dependents: readonly string[];
}
export interface PlanSource {
  readonly graph: ResourceGraph;
  readonly scope: Scope;
  readonly bindings: readonly HandleBinding[];
  readonly environment: PlanResource["environment"];
  /** Which tool owns the resource. Cloudflare does not say, so the host must. Null refuses. */
  readonly manager: (handle: string) => string | null;
  /** How often its configuration changed, normally from the history. Null refuses. */
  readonly revision: (node: ResourceNode) => number | null;
}

/**
 * Read access for plans. In that interface null means "does not exist", and a plan may then create it. So null is
 * returned only for a proven absence. Everything that is merely not known raises an error.
 */
export function planInventory(source: PlanSource): { observe(ref: string): PlanResource | null; named(kind: string, name: string): PlanResource | null; versions(ref: string): never; unread(ref: string): readonly string[] } {
  const { graph, scope, environment } = source;
  const mine = source.bindings.filter((item) => item.env === environment);
  // Over all environments, or a resource that is also assigned to another one would look safe.
  const report = identityReport(graph, scope, source.bindings);
  const { provesAbsence } = new Locator(graph, scope);
  const byHandle = new Map(mine.map((item) => [item.ref, item]));
  const own = report.rows.filter((row) => row.env === environment);
  const rows = new Map(own.map((row) => [row.handle, row]));
  const handles = new Map(own.flatMap((row) => (row.inventoryRef === null ? [] : [[row.inventoryRef, row.handle] as const])));
  const unsafe = new Set(report.problems.filter(isConflict).flatMap((problem) => problem.handles));
  const unavailable = (message: string): never => { throw new InventoryError("unavailable", message); };

  const observe = (handle: string): PlanResource | null => {
    const binding = byHandle.get(handle);
    const row = rows.get(handle);
    if (binding === undefined || row === undefined) throw new InventoryError("denied", "resource is not available");
    if (unsafe.has(handle)) throw new InventoryError("conflict", "the handle does not name one resource in one environment");
    if (row.status === "absent") return null;
    const node = row.inventoryRef === null ? undefined : graph.node(row.inventoryRef);
    if (node === undefined) return unavailable("the last scan did not show whether the resource exists");
    const manager = source.manager(handle) ?? unavailable("the owner of the resource is not known");
    const revision = source.revision(node) ?? unavailable("the revision of the resource is not known");
    // An unread Worker or binding could be one more dependent, and the plan would not list it as affected.
    if ((["worker", "binding"] as const).some((kind) => shortfalls(graph.snapshot, kind, node.account).length > 0)) return unavailable("the dependents of the resource were not read in full");
    const dependents = new Set<string>();
    for (const { node: other } of graph.dependents(node.ref).visits) {
      if (!HANDLED.has(other.kind)) continue;
      dependents.add(handles.get(other.ref) ?? unavailable("a dependent resource is not assigned to this caller"));
    }
    const region = graph.neighbours(node.ref, "out", "placed_in").map((place) => place.attrs["value"]).find((value) => typeof value === "string");
    const state: Record<string, AttrValue> = { ...node.attrs };
    return {
      ref: handle, kind: binding.kind, project: scope.project, environment, manager, region: typeof region === "string" ? region : null, identity: row.key, revision,
      state, dependents: [...dependents].sort(compareText),
    };
  };
  return {
    observe,
    /** What could still hide a dependent, such as `container: permission_unconfirmed`. Show it beside the plan. */
    unread: (handle) => {
      const seen = observe(handle);
      const ref = seen === null ? null : (rows.get(handle)?.inventoryRef ?? null);
      return ref === null ? [] : [...new Set(dependentsOf(graph, ref).missingEvidence.map((item) => `${item.kind}: ${item.reason}`))].sort(compareText);
    },
    named: (kind, name) => {
      const matches = mine.filter((item) => item.kind === kind && (item.nativeId === name || item.otherIds?.["name"] === name || rows.get(item.ref)?.status === "matched" && item.label === name));
      if (matches.length > 1) throw new InventoryError("conflict", "several resources carry this name");
      const seen = matches[0] === undefined ? null : observe(matches[0].ref);
      if (seen !== null) return seen;
      // The handle's own resource is gone, but another one may have taken the name since.
      const [inventoryKind] = isToolKind(kind) ? KIND_MAP[kind] : [];
      if (inventoryKind === undefined) return unavailable("the inventory has no such kind");
      // The provider's names are unique whoever owns them, so a name held by an unassigned resource is taken, not free.
      if ([...graph.nodes()].some((node) => node.kind === inventoryKind && node.label === name)) return unavailable("the name belongs to a resource that is not assigned to this caller");
      const open = scope.accounts.some((account) => allowedIds(account, inventoryKind) !== null || shortfalls(graph.snapshot, inventoryKind, account.alias).length > 0);
      return open || !provesAbsence ? unavailable("the scan cannot show that the name is free") : null;
    },
    versions: () => unavailable("version digests are not part of the inventory"),
  };
}
