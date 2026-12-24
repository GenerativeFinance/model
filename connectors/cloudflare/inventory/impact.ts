/**
 * Engineering questions answered by graph rules. Every item carries the path that supports it, and every answer
 * lists the evidence it lacked. Nothing is inferred from names, timing or general knowledge of the platform.
 */
import { compareText } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import { isContainment, isDependency, type ResourceGraph } from "./graph.ts";
import { card, type Card } from "./query.ts";
import { EDGE_RULES, type EdgeKind, type GapCode, type Ref, type ResourceEdge, type ResourceKind, type ResourceNode } from "./types.ts";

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
  r2_bucket: ["worker", "binding"],
  kv_namespace: ["worker", "binding"],
  ai_service: ["worker", "binding"],
  queue: ["worker", "binding", "queue_consumer"],
  durable_object_namespace: ["worker", "binding", "container"],
  workflow: ["worker", "binding"],
  container: ["worker", "binding"],
  worker: ["worker", "binding", "route", "domain", "queue_consumer", "durable_object_namespace", "workflow"],
  binding: ["binding"],
  version: ["deployment"],
  deployment: ["worker", "deployment", "route", "domain"],
  build: ["version"],
  dns_record: ["domain", "route"],
  security_policy: ["security_policy"],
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
  return answer(graph, "Which queues have missing consumers?", items, [...missing, ...coverage(graph, ["queue"])]);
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

export function affectedBy(graph: ResourceGraph, change: { readonly ref: Ref; readonly action: ChangeAction }): Answer {
  const subject = required(graph, change.ref);
  const items = new Map<Ref, Finding>();
  const roots: { ref: Ref; path: readonly EdgeKind[] }[] = [{ ref: subject.ref, path: [] }];
  if (change.action !== "update") {
    for (const visit of graph.traverse(subject.ref, { direction: "out", follow: ownedPart }).visits) {
      const path = visit.path.map((edge) => edge.kind);
      items.set(visit.node.ref, { resource: card(visit.node), rule: "contained_in_subject", path, effect: "removed" });
      roots.push({ ref: visit.node.ref, path });
    }
  }
  const direct: Effect = change.action === "delete" ? "broken" : change.action === "replace" ? "rebind" : "review";
  for (const root of roots) {
    for (const visit of graph.dependents(root.ref).visits) {
      if (visit.node.ref === subject.ref || items.has(visit.node.ref)) continue;
      const first = visit.path[0] as ResourceEdge;
      items.set(visit.node.ref, {
        resource: card(visit.node),
        rule: visit.depth === 1 ? `direct:${first.kind}` : `transitive:${first.kind}`,
        path: [...root.path, ...visit.path.map((edge) => edge.kind)],
        // Past the first step the provider contract does not say what happens, only that the chain is touched.
        effect: visit.depth === 1 ? direct : "review",
      });
    }
  }
  return answer(graph, "Which resources are affected by this change?", [...items.values()], evidence(graph, subject, [...items.keys()].map((ref) => ({ node: graph.node(ref) as ResourceNode }))));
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
    ...(ref === undefined ? coverage(graph) : []),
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
function evidence(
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
  for (const account of new Set(nodes.map((node) => node.account))) {
    const kinds = new Set(nodes.filter((node) => node.account === account).flatMap((node) => DEPENDENT_SOURCES[node.kind] ?? []));
    found.push(...coverage(graph, [...kinds].filter(allowed), account));
  }
  // A reference that could not be resolved might point at the subject or at one of its dependents.
  for (const item of graph.snapshot.unresolved) {
    const from = graph.node(item.from) as ResourceNode;
    if (item.status === "missing" || refs.has(from.ref) || !targets.has(`${item.targetKind}|${from.account}`)) continue;
    if (EDGE_RULES[item.edge].dependency !== "forward" || !allowed(from.kind) || options.edges?.has(item.edge) === false) continue;
    found.push({ kind: from.kind, account: from.account, zone: from.zone, reason: item.status, operation: null, subject: item.from });
  }
  // So might a record that names no target, or a kind whose callers no read can show.
  for (const gap of graph.snapshot.gaps) {
    if (gap.code !== "link_missing") continue;
    const relevant =
      gap.subject === null
        ? nodes.some((node) => node.kind === gap.kind && node.account === gap.account && node.provenance.operation === gap.operation)
        : targets.has(`${gap.kind}|${gap.account}`) && !refs.has(gap.subject) && allowed((graph.node(gap.subject) as ResourceNode).kind);
    if (relevant) found.push({ kind: gap.kind, account: gap.account, zone: gap.zone, reason: gap.code, operation: gap.operation, subject: gap.subject });
  }
  return found;
}

function coverage(graph: ResourceGraph, kinds?: readonly ResourceKind[], account?: string): readonly MissingEvidence[] {
  const { cells, accounts, plane } = graph.snapshot;
  const found: MissingEvidence[] = [];
  const relevant = cells.filter((cell) => (kinds === undefined || kinds.includes(cell.kind) || plane === "intended") && (account === undefined || cell.account === account));
  for (const cell of relevant) {
    if (cell.state === "complete") continue;
    const gap = graph.snapshot.gaps.find((item) => item.operation === cell.operation && item.account === cell.account && item.zone === cell.zone && item.subject === cell.parent);
    found.push({ kind: cell.kind, account: cell.account, zone: cell.zone, reason: gap?.code ?? "unavailable", operation: cell.operation, subject: cell.parent });
  }
  if (plane === "observed" && kinds !== undefined) {
    // Children are read per parent, so a kind without any cell is missing only if its parents exist and were skipped.
    for (const { alias } of accounts) {
      if (account !== undefined && alias !== account) continue;
      for (const kind of kinds) {
        if (cells.some((cell) => cell.kind === kind && cell.account === alias)) continue;
        if (PER_PARENT[kind] !== undefined && !hasParent(graph, alias, PER_PARENT[kind])) continue;
        found.push({ kind, account: alias, zone: null, reason: "not_attempted", operation: null, subject: null });
      }
    }
  }
  return found;
}

const PER_PARENT: Partial<Record<ResourceKind, ResourceKind>> = { binding: "worker", version: "worker", build: "worker", queue_consumer: "queue", route: "zone" };

function hasParent(graph: ResourceGraph, account: string, kind: ResourceKind): boolean {
  if (kind === "zone") return (graph.snapshot.accounts.find((item) => item.alias === account)?.zones.length ?? 0) > 0;
  for (const node of graph.nodes()) if (node.kind === kind && node.account === account) return true;
  return false;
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
