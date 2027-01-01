/**
 * Engineering questions answered by graph rules. Every item carries the path that supports it, and every answer
 * lists the evidence it lacked. Nothing is inferred from names, timing or general knowledge of the platform.
 */
import { compareText } from "./canonical.ts";
import { card, type Card } from "./card.ts";
import { containedShortfalls, isBlindSpot, shortfalls, type Shortfall } from "./coverage.ts";
import { InventoryError } from "./errors.ts";
import { isContainment, isDependency, type ResourceGraph } from "./graph.ts";
import { isImmutableSnapshot, type SnapshotBody } from "./snapshot.ts";
import { EDGE_RULES, type EdgeKind, type Gap, type GapCode, type Ref, type ResourceEdge, type ResourceKind, type ResourceNode, type UnresolvedReference } from "./types.ts";

export const RULES_VERSION = "cf-discovery.rules/1";

export interface Finding {
  readonly resource: Card;
  readonly rule: string;
  /** Edge kinds from the subject to this resource. Empty when the rule is about the resource itself. */
  readonly path: readonly EdgeKind[];
  readonly effect?: Effect;
}

export interface MissingEvidence {
  readonly kind: ResourceKind;
  readonly account: string;
  readonly zone: string | null;
  readonly reason: GapCode | "not_attempted" | "missing" | "hidden" | "unknown" | "ambiguous";
  readonly operation: string | null;
  readonly subject: Ref | null;
}

export interface Answer {
  readonly rules: typeof RULES_VERSION;
  readonly plane: "intended" | "observed";
  readonly question: string;
  /** `complete`: the listed items are all there are. `partial`: they are true, but others may exist. */
  readonly status: "complete" | "partial";
  readonly items: readonly Finding[];
  readonly missingEvidence: readonly MissingEvidence[];
}

/** Kinds whose enumeration must be complete before "nothing else depends on this" can be said. */
const DEPENDENT_SOURCES: Partial<Record<ResourceKind, readonly ResourceKind[]>> = {
  d1_database: ["worker", "binding"],
  r2_bucket: ["worker", "binding", "domain"],
  kv_namespace: ["worker", "binding"],
  ai_service: ["worker", "binding"],
  queue: ["worker", "binding", "queue_consumer"],
  durable_object_namespace: ["worker", "binding", "container"],
  workflow: ["worker", "binding"],
  container: ["worker", "binding"],
  worker: ["worker", "binding", "route", "domain", "queue_consumer", "durable_object_namespace", "workflow"],
  pages_project: ["domain", "dns_record"],
  binding: ["binding"],
  version: ["deployment"],
  deployment: ["worker", "deployment", "route", "domain"],
  build: ["version"],
  dns_record: ["domain", "route", "dns_record"],
  security_policy: ["security_policy", "domain"],
};

/** Kinds a chain of dependencies can pass through on its way to a Worker. */
const LEADS_TO_WORKER: readonly ResourceKind[] = ["worker", "pages_project", "binding", "durable_object_namespace", "workflow", "container"];

export function workersDependingOn(graph: ResourceGraph, ref: Ref): Answer {
  const subject = required(graph, ref);
  const { visits } = graph.dependents(ref);
  const items = visits
    .filter((visit) => visit.node.kind === "worker" || visit.node.kind === "pages_project")
    .map((visit) => ({ resource: card(visit.node), rule: visit.depth <= 2 ? "binds_directly" : "depends_through_another_resource", path: visit.path.map((edge) => edge.kind) }));
  return answer(graph, "Which Workers depend on this resource?", items, evidence(graph, subject, visits, { through: LEADS_TO_WORKER }));
}

export function routesReaching(graph: ResourceGraph, ref: Ref): Answer {
  const subject = required(graph, ref, ["deployment", "version", "worker", "pages_project"]);
  const entry = new Set<EdgeKind>(["routes_to", "hosts", "serves_via", "activates"]);
  // Only entry edges count. A Worker reached through another Worker's binding is a dependency, not a route.
  const { visits } = graph.traverse(ref, { direction: "in", follow: (edge) => entry.has(edge.kind) && !isZeroShare(edge) });
  const items = visits
    .filter((visit) => visit.node.kind === "route" || visit.node.kind === "domain")
    .map((visit) => ({ resource: card(visit.node), rule: "entry_point", path: visit.path.map((edge) => edge.kind) }));
  return answer(graph, "Which routes reach this resource?", items, evidence(graph, subject, visits, { through: ["route", "domain", "deployment", "worker", "pages_project"], edges: entry }));
}

export function queuesMissingConsumers(graph: ResourceGraph): Answer {
  const items: Finding[] = [];
  const missing: MissingEvidence[] = [];
  for (const queue of ofKind(graph, "queue")) {
    const consumers = graph.neighbours(queue.ref, "in", "consumes");
    const orphaned = consumers.filter((consumer) => consumer.attrs["type"] === "worker" && graph.edges(consumer.ref, "out", "handled_by").length === 0);
    if (consumers.length === 0) {
      const cells = graph.snapshot.cells.filter((cell) => cell.kind === "queue_consumer" && cell.parent === queue.ref);
      // No consumer in the graph is a finding only after the consumers of this very queue were read in full.
      const proven = graph.snapshot.plane === "intended" ? intendedComplete(graph) : cells.length > 0 && cells.every((cell) => cell.state === "complete");
      if (!proven) missing.push({ kind: "queue_consumer", account: queue.account, zone: null, reason: "not_attempted", operation: "queues.consumers", subject: queue.ref });
      else items.push({ resource: card(queue), rule: isDeadLetter(graph, queue.ref) ? "dead_letter_queue_without_consumer" : "no_consumer", path: [] });
    }
    for (const consumer of orphaned) {
      const status = graph.snapshot.unresolved.find((item) => item.from === consumer.ref && item.edge === "handled_by")?.status ?? "unknown";
      if (status === "missing") items.push({ resource: card(queue), rule: "consumer_worker_missing", path: ["consumes"] });
      else missing.push({ kind: "worker", account: queue.account, zone: null, reason: status, operation: null, subject: consumer.ref });
    }
  }
  return answer(graph, "Which queues have missing consumers?", items, [...missing, ...allReads(graph, ["queue"])]);
}

export function dependentsOf(graph: ResourceGraph, ref: Ref): Answer {
  const subject = required(graph, ref);
  const { visits } = graph.dependents(ref);
  const items = visits.map((visit) => ({
    resource: card(visit.node),
    rule: visit.depth === 1 ? "direct" : "transitive",
    path: visit.path.map((edge) => edge.kind),
  }));
  return answer(graph, "Which resources depend on this resource?", items, evidence(graph, subject, visits));
}

/** Configuration sources to edit when `ref` moves: its own, those of its dependents, and what they inherit from. */
export function configurationsForMigration(graph: ResourceGraph, ref: Ref): Answer {
  const subject = required(graph, ref);
  const found = new Map<Ref, Finding>();
  const { visits } = graph.dependents(ref, { follow: (edge) => isDependency(edge) && edge.kind !== "configured_by" && edge.kind !== "inherits_from" });
  const affected = [{ node: subject, path: [] as readonly ResourceEdge[] }, ...visits];
  const unowned: MissingEvidence[] = [];
  for (const { node, path } of affected) {
    const edges = graph.edges(node.ref, "out", "configured_by");
    if (edges.length === 0 && node.kind !== "config" && node.kind !== "placement") {
      unowned.push({ kind: "config", account: node.account, zone: node.zone, reason: "link_missing", operation: null, subject: node.ref });
    }
    for (const edge of edges) {
      const chain = [edge, ...graph.traverse(edge.to, { direction: "out", follow: (item) => item.kind === "inherits_from" }).visits.flatMap((visit) => visit.path.slice(-1))];
      for (const step of chain) {
        const config = graph.node(step.to) as ResourceNode;
        if (found.has(config.ref)) continue;
        const rule = step.kind === "inherits_from" ? "inherited_configuration" : path.length === 0 ? "declares_the_resource" : "declares_a_dependent";
        found.set(config.ref, { resource: card(config), rule, path: [...path.map((item) => item.kind), step.kind] });
      }
    }
  }
  return answer(graph, "Which configurations must change before a migration?", [...found.values()], [...unowned, ...evidence(graph, subject, visits)]);
}

export type ChangeAction = "update" | "replace" | "delete";
/** - `removed`: goes away with the subject. `broken`: a required target disappears. `rebind`: must point at the new one. `review`: behaviour may change. */
export type Effect = "removed" | "broken" | "rebind" | "review";

export function affectedBy(graph: ResourceGraph, change: { readonly ref: Ref; readonly action: ChangeAction }, visible?: (node: ResourceNode) => boolean): Answer {
  const subject = required(graph, change.ref);
  if (visible?.(subject) === false) throw new InventoryError("denied", "resource is not available");
  const items = new Map<Ref, Finding>();
  const roots = new Map<Ref, readonly EdgeKind[]>([[subject.ref, []]]);
  const visibility = visible === undefined ? {} : { visible };
  let withheld = false;
  if (change.action !== "update") {
    const owned = graph.traverse(subject.ref, { direction: "out", follow: ownedPart, ...visibility });
    withheld = owned.withheld;
    for (const visit of owned.visits) {
      const path = visit.path.map((edge) => edge.kind);
      items.set(visit.node.ref, { resource: card(visit.node), rule: "contained_in_subject", path, effect: "removed" });
      roots.set(visit.node.ref, path);
    }
  }
  const direct: Effect = change.action === "delete" ? "broken" : change.action === "replace" ? "rebind" : "review";
  // One walk from all parts at once. A walk per part would visit a densely connected account again for every Worker.
  const dependents = graph.dependents([...roots.keys()], visibility);
  withheld ||= dependents.withheld;
  for (const visit of dependents.visits) {
    const { path, depth } = visit;
    const first = path[0] as ResourceEdge;
    items.set(visit.node.ref, {
      resource: card(visit.node),
      rule: depth === 1 ? `direct:${first.kind}` : `transitive:${first.kind}`,
      path: [...(roots.get(first.to) ?? []), ...path.map((edge) => edge.kind)],
      // Past the first step the provider contract does not say what happens, only that the chain is touched.
      effect: depth === 1 ? direct : "review",
    });
  }
  const reached = [...items.keys()].map((ref) => ({ node: graph.node(ref) as ResourceNode }));
  // Parts that nobody has seen would go away as well.
  const contained = change.action === "update" ? [] : missingReads(graph, containedShortfalls(graph.snapshot, subject));
  const missing = [...contained, ...evidence(graph, subject, reached)].filter((item) => {
    const source = item.subject === null ? undefined : graph.node(item.subject);
    if (source === undefined || visible?.(source) !== false) return true;
    withheld = true;
    return false;
  });
  if (withheld) missing.push({ kind: subject.kind, account: subject.account, zone: subject.zone, reason: "target_hidden", operation: null, subject: subject.ref });
  return answer(graph, "Which resources are affected by this change?", [...items.values()], missing);
}

/** Everything the snapshot knows it does not know, for one resource or for all. */
export function missingEvidence(graph: ResourceGraph, ref?: Ref): Answer {
  const { gaps, unresolved } = graph.snapshot;
  if (ref !== undefined) required(graph, ref);
  const reasons: MissingEvidence[] = [
    ...gaps.filter((gap) => ref === undefined || gap.subject === ref).map((gap) => ({ kind: gap.kind, account: gap.account, zone: gap.zone, reason: gap.code, operation: gap.operation, subject: gap.subject })),
    ...unresolved.filter((item) => ref === undefined || item.from === ref).map((item) => {
      const from = graph.node(item.from) as ResourceNode;
      return { kind: item.targetKind, account: from.account, zone: from.zone, reason: item.status, operation: null, subject: item.from };
    }),
    ...(ref === undefined ? graph.snapshot.cells.filter((cell) => cell.state !== "complete").flatMap((cell) => missingReads(graph, [{ ...cell, subject: cell.parent }])) : []),
  ];
  const subjects = new Set(reasons.flatMap((item) => (item.subject === null ? [] : [item.subject])));
  const items = [...subjects].flatMap((subject) => {
    const node = graph.node(subject);
    return node === undefined ? [] : [{ resource: card(node), rule: "has_missing_evidence", path: [] }];
  });
  return answer(graph, "Which evidence is missing?", items, reasons);
}

function required(graph: ResourceGraph, ref: Ref, kinds?: readonly ResourceKind[]): ResourceNode {
  const node = graph.node(ref);
  if (node === undefined) throw new InventoryError("denied", "resource is not available");
  if (kinds !== undefined && !kinds.includes(node.kind)) throw new InventoryError("invalid", `question does not apply to ${node.kind}`);
  return node;
}

/** Bindings, versions and deployments live and die with their Worker, though `has_binding` reads as a dependency. */
function ownedPart(edge: ResourceEdge): boolean {
  return isContainment(edge) || edge.kind === "has_binding";
}

function isZeroShare(edge: ResourceEdge): boolean {
  return edge.kind === "activates" && edge.attrs["percentage"] === 0;
}

function isDeadLetter(graph: ResourceGraph, queue: Ref): boolean {
  return graph.edges(queue, "in", "dead_letters_to").length > 0;
}

function ofKind(graph: ResourceGraph, kind: ResourceKind): readonly ResourceNode[] {
  return [...graph.nodes()].filter((node) => node.kind === kind).sort((a, b) => compareText(a.label, b.label) || compareText(a.ref, b.ref));
}

function intendedComplete(graph: ResourceGraph): boolean {
  return graph.snapshot.cells.length > 0 && graph.snapshot.cells.every((cell) => cell.state === "complete");
}

/**
 * Reasons why more dependents could exist than the graph shows. A dependent can be missing at any step of a chain, so
 * every resource already reached counts, not only the subject.
 */
export function evidence(
  graph: ResourceGraph,
  subject: ResourceNode,
  reached: readonly { readonly node: ResourceNode }[],
  options: { readonly through?: readonly ResourceKind[]; readonly edges?: ReadonlySet<EdgeKind> } = {},
): readonly MissingEvidence[] {
  const nodes = [subject, ...reached.map((visit) => visit.node)];
  const refs = new Set(nodes.map((node) => node.ref));
  const targets = new Set(nodes.map((node) => `${node.kind}|${node.account}`));
  const allowed = (kind: ResourceKind): boolean => options.through?.includes(kind) ?? true;
  const found: MissingEvidence[] = [];
  const byAccount = Map.groupBy(nodes, (node) => node.account);
  const index = evidenceOf(graph);
  for (const [account, local] of byAccount) {
    const kinds = new Set(local.flatMap((node) => DEPENDENT_SOURCES[node.kind] ?? []));
    // The names of a bucket matter only to that bucket. Everything else has its names from other reads.
    const matters = ({ operation, subject }: Shortfall, kind: ResourceKind): boolean =>
      kind !== "domain" || (operation !== "r2.custom_domains" && operation !== "r2.list") || (operation === "r2.custom_domains" && subject !== null && refs.has(subject));
    for (const kind of kinds) if (allowed(kind)) found.push(...missingReads(graph, shortfalls(graph.snapshot, kind, account).filter((read) => matters(read, kind))));
  }
  // A reference that could not be resolved might point at the subject or at one of its dependents.
  const unresolved = byAccount.size === 1 ? index.unresolved.get(subject.account) ?? [] : graph.snapshot.unresolved;
  for (const item of unresolved) {
    const from = graph.node(item.from) as ResourceNode;
    if (item.status === "missing" || refs.has(from.ref) || !targets.has(`${item.targetKind}|${from.account}`)) continue;
    if (EDGE_RULES[item.edge].dependency !== "forward" || !allowed(from.kind) || options.edges?.has(item.edge) === false) continue;
    found.push({ kind: from.kind, account: from.account, zone: from.zone, reason: item.status, operation: null, subject: item.from });
  }
  // So might a record that names no target, or a kind whose callers no read can show.
  const gaps = byAccount.size === 1 ? index.gaps.get(subject.account) ?? [] : graph.snapshot.gaps;
  for (const gap of gaps) {
    if (!isOpenLink(gap, targets, refs, nodes)) continue;
    const source = gap.subject === null ? undefined : graph.node(gap.subject);
    if (source !== undefined && !allowed(source.kind)) continue;
    found.push({ kind: gap.kind, account: gap.account, zone: gap.zone, reason: gap.code, operation: gap.operation, subject: gap.subject });
  }
  return found;
}

function isOpenLink(gap: Gap, targets: ReadonlySet<string>, refs: ReadonlySet<Ref>, nodes: readonly ResourceNode[]): boolean {
  // An app with a wildcard or a path guards hosts that could not be named. Here the subject is the target of the link.
  if (gap.code === "link_missing" && gap.operation === "access.apps" && gap.kind === "domain") return gap.subject !== null && refs.has(gap.subject);
  if (gap.subject === null) return gap.code === "link_missing" && nodes.some((node) => node.kind === gap.kind && node.account === gap.account && node.provenance.operation === gap.operation);
  if (refs.has(gap.subject)) return false;
  // A binding of a type nobody knows could point at anything a binding can point at.
  if (gap.code === "unknown_type" && gap.kind === "binding") return EDGE_RULES.targets.to.some((kind) => targets.has(`${kind}|${gap.account}`));
  // `ambiguous_name` for a build comes from two successful builds of one commit. Other ambiguous names are unresolved references.
  return (gap.code === "link_missing" || (gap.code === "ambiguous_name" && gap.kind === "build")) && targets.has(`${gap.kind}|${gap.account}`);
}

function allReads(graph: ResourceGraph, kinds: readonly ResourceKind[]): readonly MissingEvidence[] {
  return graph.snapshot.accounts.flatMap(({ alias }) => kinds.flatMap((kind) => missingReads(graph, shortfalls(graph.snapshot, kind, alias))));
}

interface EvidenceIndex {
  readonly gaps: ReadonlyMap<string, readonly Gap[]>;
  readonly unresolved: ReadonlyMap<string, readonly UnresolvedReference[]>;
  readonly firstGap: ReadonlyMap<string, Gap>;
}
const evidenceIndexes = new WeakMap<SnapshotBody, EvidenceIndex>();
const gapKey = (account: string, operation: string | null, zone: string | null, subject: Ref | null): string =>
  JSON.stringify([account, operation, zone, subject]);

function evidenceOf(graph: ResourceGraph): EvidenceIndex {
  const { snapshot } = graph;
  const existing = evidenceIndexes.get(snapshot);
  if (existing !== undefined) return existing;
  const firstGap = new Map<string, Gap>();
  for (const gap of snapshot.gaps) {
    const key = gapKey(gap.account, gap.operation, gap.zone, gap.subject);
    if (!firstGap.has(key)) firstGap.set(key, gap);
  }
  const index = {
    gaps: Map.groupBy(snapshot.gaps, (gap) => gap.account),
    unresolved: Map.groupBy(snapshot.unresolved, (link) => graph.node(link.from)?.account ?? ""),
    firstGap,
  };
  if (isImmutableSnapshot(snapshot)) evidenceIndexes.set(snapshot, index);
  return index;
}

function missingReads(graph: ResourceGraph, reads: readonly Omit<Shortfall, "state">[]): readonly MissingEvidence[] {
  if (reads.length === 0) return [];
  const { firstGap } = evidenceOf(graph);
  return reads.map(({ kind, account, zone, operation, subject, ...rest }) => {
    const of = (who: Ref | null): Gap | undefined => firstGap.get(gapKey(account, operation, zone, who));
    // A read that was never confirmed has one gap for the account and none for each resource.
    const gap = of(subject) ?? of(null);
    return { kind, account, zone, reason: "state" in rest && isBlindSpot(rest.state as Shortfall["state"]) ? "unsupported" : gap?.code ?? ("state" in rest && rest.state === "not_attempted" ? "not_attempted" : "unavailable"), operation, subject };
  });
}

function answer(graph: ResourceGraph, question: string, items: readonly Finding[], missing: readonly MissingEvidence[]): Answer {
  const unique = new Map(missing.map((item) => [JSON.stringify([item.kind, item.account, item.zone, item.reason, item.operation, item.subject]), item]));
  return {
    rules: RULES_VERSION,
    plane: graph.snapshot.plane,
    question,
    status: unique.size === 0 ? "complete" : "partial",
    items: [...items].sort((a, b) => compareText(a.resource.kind, b.resource.kind) || compareText(a.resource.label, b.resource.label) || compareText(a.resource.ref, b.resource.ref) || compareText(a.rule, b.rule)),
    missingEvidence: [...unique].sort(([a], [b]) => compareText(a, b)).map(([, item]) => item),
  };
}

/** Exposed so documentation and tests can show the direction rules without copying them. */
export function dependencyEdges(): readonly EdgeKind[] {
  return (Object.keys(EDGE_RULES) as EdgeKind[]).filter((kind) => EDGE_RULES[kind].dependency === "forward");
}
