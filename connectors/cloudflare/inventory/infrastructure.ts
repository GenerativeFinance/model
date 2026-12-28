/**
 * One resource with everything around it at one time: what leads to it, which code serves, which data services it
 * needs, whether its logs are kept, what changed and what a change would touch.
 *
 * Every part says separately whether it was read in full. An empty list with an open reason is not "none".
 */
import { compareText } from "./canonical.ts";
import { card, type Card } from "./card.ts";
import { shortfalls } from "./coverage.ts";
import { isDependency, type ResourceGraph } from "./graph.ts";
import { affectedBy, type ChangeAction, type Effect } from "./impact.ts";
import type { IntentComparison, IntentRow } from "./intent/compare.ts";
import { servingOf, type Serving } from "./serving.ts";
import type { EdgeKind, Ref, ResourceKind, ResourceNode, UnresolvedReference } from "./types.ts";

export interface Entrance {
  readonly resource: Card;
  readonly by: EdgeKind;
  /** Access apps and rulesets in front of it, as far as they were joined to it by name. */
  readonly guards: readonly Card[];
}
export interface Need {
  readonly binding: string;
  readonly type: string | null;
  readonly target: Card | null;
  /** `value`: a variable or a secret, which points at nothing. `withheld`: the caller may not see the target. */
  readonly state: "resolved" | "value" | "withheld" | UnresolvedReference["status"];
}
export interface Watch {
  readonly resource: Card;
  /** Null: not read. */
  readonly logs: boolean | null;
  readonly logpush: boolean | null;
}
export interface Picture {
  readonly resource: Card;
  readonly entrances: readonly Entrance[];
  readonly serving: Serving | null;
  readonly needs: readonly Need[];
  /** Every place that keeps data and is reached from here, directly or through other Workers. */
  readonly data: readonly { readonly resource: Card; readonly depth: number; readonly through: readonly string[] }[];
  /** The resource itself and each Worker that it calls. A fault in one of these shows only where logs are kept. */
  readonly monitoring: readonly Watch[];
  readonly impact: { readonly action: ChangeAction; readonly affected: readonly { readonly resource: Card; readonly effect: Effect | null; readonly rule: string }[] };
  /** Ways in from the internet that need no route or domain. Null: not read. Empty for a kind that has none. */
  readonly exposure: Readonly<Record<string, boolean | readonly string[] | null>>;
  /** What the files of the repository say about it. Null: nobody compared, or no file names it. */
  readonly intent: IntentRow | null;
  /** Reasons why a part may show too little. A part without an entry was read in full. */
  readonly open: Readonly<Partial<Record<Part, readonly string[]>>>;
}
export type Part = "exposure" | "entrances" | "serving" | "needs" | "data" | "monitoring" | "impact" | "intent";

export interface PictureOptions {
  readonly action?: ChangeAction;
  readonly intent?: IntentComparison;
  readonly visible?: (node: ResourceNode) => boolean;
}

const STORES: ReadonlySet<ResourceKind> = new Set(["d1_database", "r2_bucket", "kv_namespace", "queue", "durable_object_namespace", "ai_service"]);
const ENTRANCES = ["routes_to", "hosts", "handled_by"] as const;
const VALUES: ReadonlySet<unknown> = new Set(["plain_text", "json", "secret_text", "text_blob", "data_blob", "wasm_module", "assets", "version_metadata"]);
/** The connector has no read for these, so no scan can say that there are none. */
const NEVER_READ = ["tail consumers", "alert policies"] as const;
const flag = (value: unknown): boolean | null => (typeof value === "boolean" ? value : null);
const runs = (node: ResourceNode): boolean => node.kind === "worker" || node.kind === "pages_project";

export function pictureOf(graph: ResourceGraph, node: ResourceNode, options: PictureOptions = {}): Picture {
  const { action = "update", intent, visible = () => true } = options;
  const { snapshot } = graph;
  const open = new Map<Part, Set<string>>();
  const doubt = (part: Part, ...reasons: readonly string[]): void => void (reasons.length > 0 && open.set(part, new Set([...(open.get(part) ?? []), ...reasons])));
  /** Reads of these kinds that could have shown more. One that belongs to another parent has nothing to do with this one. */
  const unread = (kinds: readonly ResourceKind[], own?: Ref): string[] =>
    kinds.flatMap((kind) => shortfalls(snapshot, kind, node.account)).filter((item) => own === undefined || item.subject === null || item.subject === own).map((item) => `${item.kind}: ${item.state}`);

  const entrances = ENTRANCES.flatMap((kind) => graph.neighbours(node.ref, "in", kind).flatMap((from): Entrance[] => {
    if (!visible(from)) return doubt("entrances", "withheld"), [];
    const guards = graph.neighbours(from.ref, "out", "protected_by");
    if (!guards.every(visible)) doubt("entrances", "withheld");
    return [{ resource: card(from), by: kind, guards: guards.filter(visible).map(card) }];
  }));
  if (runs(node)) doubt("entrances", ...unread(node.kind === "worker" ? ["route", "domain", "queue_consumer"] : ["domain"]));

  const exposure = exposureOf(node);
  doubt("exposure", ...Object.entries(exposure).filter(([, value]) => value === null).map(([name]) => `${name}: not read`));
  if (node.kind === "r2_bucket") {
    // The number of public names comes from the bucket. Names in zones outside the grant are not shown.
    const count = node.attrs["public_domains"];
    if (typeof count !== "number") doubt("entrances", "custom domains: not read");
    else if (count > entrances.filter((item) => item.by === "hosts" && graph.node(item.resource.ref)?.attrs["enabled"] === true).length) doubt("entrances", "custom domains: not all shown");
  }

  const needs = needsOf(graph, node, visible);
  if (node.kind === "worker") doubt("needs", ...unread(["binding"], node.ref));
  doubt("needs", ...needs.filter((item) => !["resolved", "value"].includes(item.state)).map((item) => `target ${item.state}`));

  const walk = graph.dependencies(node.ref, { visible });
  const data = walk.visits.filter((visit) => STORES.has(visit.node.kind)).map((visit) => ({ resource: card(visit.node), depth: visit.depth, through: visit.path.flatMap((edge) => (edge.kind === "has_binding" ? [(graph.node(edge.to) as ResourceNode).label] : [])) }));
  const called = [node, ...walk.visits.map((visit) => visit.node)].filter(runs);
  if (walk.withheld) doubt("data", "withheld");
  for (const worker of called) {
    if (worker.kind === "worker") doubt("data", ...unread(["binding"], worker.ref));
    doubt("data", ...needsOf(graph, worker, visible).filter((item) => !["resolved", "value"].includes(item.state)).map((item) => `target ${item.state}`));
  }

  const monitoring = called.map((item): Watch => ({ resource: card(item), logs: flag(item.attrs["observability"]), logpush: flag(item.attrs["logpush"]) }));
  if (called.length > 0) doubt("monitoring", ...NEVER_READ.map((name) => `${name}: no read exists`));
  if (monitoring.some((item) => item.logs === null)) doubt("monitoring", "log settings: not read");

  const serving = runs(node) ? servingOf(graph, node.ref) : null;
  const hiddenVersion = serving !== null && [...serving.active.map((item) => item.ref), ...(serving.newest === null ? [] : [serving.newest])].some((ref) => !visible(graph.node(ref) as ResourceNode));
  if (serving !== null) doubt("serving", ...(hiddenVersion ? ["withheld"] : serving.doubts));

  const change = affectedBy(graph, { ref: node.ref, action });
  const affected = change.items.filter((item) => visible(graph.node(item.resource.ref) as ResourceNode));
  // How much is withheld is not told, only that something is.
  if (affected.length < change.items.length) doubt("impact", "withheld");
  doubt("impact", ...change.missingEvidence.map((item) => `${item.kind}: ${item.reason}`));

  const row = intent?.rows.find((item) => item.observed === node.ref) ?? null;
  if (intent === undefined) doubt("intent", "not compared");
  else if (row === null) doubt("intent", "no file declares it");
  return {
    resource: card(node), entrances, exposure, serving: hiddenVersion ? null : serving, needs, data, monitoring,
    impact: { action, affected: affected.map(({ resource, effect, rule }) => ({ resource, effect: effect ?? null, rule })) }, intent: row,
    open: Object.fromEntries([...open].map(([part, reasons]) => [part, [...reasons].sort(compareText)])),
  };
}

function exposureOf(node: ResourceNode): Picture["exposure"] {
  const names = { worker: ["workers_dev", "preview_urls"], r2_bucket: ["public_address", "cors"] }[node.kind as string] ?? [];
  return Object.fromEntries(names.map((name) => {
    const value = node.attrs[name];
    return [name, typeof value === "boolean" || Array.isArray(value) ? (value as boolean | readonly string[]) : null];
  }));
}

function needsOf(graph: ResourceGraph, node: ResourceNode, visible: (node: ResourceNode) => boolean): readonly Need[] {
  return graph.neighbours(node.ref, "out", "has_binding").map((binding): Need => {
    const type = typeof binding.attrs["type"] === "string" ? binding.attrs["type"] : null;
    const [target] = graph.neighbours(binding.ref, "out", "targets");
    const common = { binding: binding.label, type };
    if (target !== undefined) return visible(target) ? { ...common, target: card(target), state: "resolved" } : { ...common, target: null, state: "withheld" };
    const missing = graph.snapshot.unresolved.find((item) => item.from === binding.ref);
    return { ...common, target: null, state: missing?.status ?? (VALUES.has(type) ? "value" : "unknown") };
  }).sort((a, b) => compareText(a.binding, b.binding));
}

export interface Imbalance {
  readonly resource: Card;
  readonly problem: "no_entrance" | "no_logs" | "needs_missing_target" | "newest_not_serving" | "serving_unknown";
}
/** Resources that deserve a look, over the whole estate. Only what complete reads show is listed. */
export function imbalances(graph: ResourceGraph, visible: (node: ResourceNode) => boolean = () => true): readonly Imbalance[] {
  const found: Imbalance[] = [];
  for (const node of graph.nodes()) {
    if (!runs(node) || !visible(node)) continue;
    const report = (problem: Imbalance["problem"]): void => void found.push({ resource: card(node), problem });
    const { snapshot } = graph;
    const called = graph.edges(node.ref, "in").some((edge) => isDependency(edge));
    // Whoever may not see a caller learns nothing about it, not even that one exists.
    const callers = ["route", "domain", "queue_consumer", "binding", "workflow", "durable_object_namespace", "container"] as const;
    if (!called && callers.every((kind) => shortfalls(snapshot, kind, node.account).length === 0)) report("no_entrance");
    if (node.attrs["observability"] === false && node.attrs["logpush"] !== true) report("no_logs");
    if (needsOf(graph, node, visible).some((item) => item.state === "missing")) report("needs_missing_target");
    const { active, doubts } = servingOf(graph, node.ref);
    if (active.length === 0) report("serving_unknown");
    else if (doubts.includes("active_version_not_newest")) report("newest_not_serving");
  }
  return found.sort((a, b) => compareText(a.problem, b.problem) || compareText(a.resource.label, b.resource.label) || compareText(a.resource.ref, b.resource.ref));
}
