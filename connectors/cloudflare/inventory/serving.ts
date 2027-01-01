/**
 * Which code answers requests now, as far as a scan shows it. The newest upload is not evidence for that: an upload can
 * wait, a deployment can split traffic, and a rollback serves an older version.
 */
import type { ResourceGraph } from "./graph.ts";
import { InventoryError } from "./errors.ts";
import type { History } from "./history.ts";
import type { Ref, ResourceNode } from "./types.ts";

export type ServingDoubt =
  | "active_version_unknown"
  | "versions_not_fully_read"
  | "several_active_versions"
  /** The version that serves is older than the newest upload, as after a rollback. */
  | "active_version_not_newest"
  | "build_link_missing";
export interface ServingVersion {
  readonly ref: Ref;
  /** Number of the Worker version. Pages has none. */
  readonly number: number | null;
  readonly commit: string | null;
  /** Share of requests. */
  readonly percentage: number;
}
export interface Serving {
  /** Empty when it is not known. */
  readonly active: readonly ServingVersion[];
  readonly newest: Ref | null;
  /** `active` can be relied on only without `active_version_unknown` and `versions_not_fully_read`. */
  readonly doubts: readonly ServingDoubt[];
}

const VERSION_READS = ["workers.versions", "workers.deployments"] as const;
const text = (value: unknown): string | null => (typeof value === "string" ? value : null);
const numberOf = (node: ResourceNode): number | null => (typeof node.attrs["number"] === "number" ? node.attrs["number"] : null);

function servingInputs(graph: ResourceGraph, ref: Ref) {
  const node = graph.node(ref);
  if (node === undefined || (node.kind !== "worker" && node.kind !== "pages_project")) throw new InventoryError("invalid", "only a Worker or a Pages project serves code");
  const deploymentEdges = graph.edges(ref, "out", "serves_via");
  const versionEdges = node.kind === "worker" ? graph.edges(ref, "out", "has_version") : [];
  const deployments = deploymentEdges.map((edge) => graph.node(edge.to)!);
  const versions = versionEdges.map((edge) => graph.node(edge.to)!);
  const reads: readonly string[] = node.kind === "worker" ? VERSION_READS : ["pages.deployments"];
  const cells = graph.coverageOf(ref).filter((cell) => reads.includes(cell.operation));
  return { node, deployments, versions, deploymentEdges, versionEdges, reads, cells };
}

/** A serving answer depends on the visibility of the deployment itself and the versions it compares. */
export function observeServing(graph: ResourceGraph, ref: Ref, visible: (node: ResourceNode) => boolean): { serving: Serving | null; observedAt: string | null } {
  const inputs = servingInputs(graph, ref);
  const { node, deployments, versions, cells, deploymentEdges, versionEdges } = inputs;
  if (![node, ...deployments, ...versions].every(visible)) return { serving: null, observedAt: null };
  const time = (earliest: string, observed: string): string => Date.parse(observed) < Date.parse(earliest) ? observed : earliest;
  const cellsById = new Map(cells.map((cell) => [cell.id, cell.observedAt]));
  const observations = [
    ...cells.map((cell) => cell.observedAt),
    ...[...deployments, ...versions].map((item) => cellsById.get(item.cell) ?? item.provenance.observedAt),
    ...[...deploymentEdges, ...versionEdges, ...deployments.flatMap((item) => graph.edges(item.ref, "out", "activates"))].map((edge) => edge.provenance.observedAt),
  ];
  return { serving: calculateServing(graph, inputs), observedAt: observations.reduce(time, node.provenance.observedAt) };
}

export function servingOf(graph: ResourceGraph, ref: Ref): Serving {
  return calculateServing(graph, servingInputs(graph, ref));
}

function calculateServing(graph: ResourceGraph, { node, deployments, versions, reads, cells }: ReturnType<typeof servingInputs>): Serving {
  const nothing = (doubt: ServingDoubt, newest: Ref | null = null): Serving => ({ active: [], newest, doubts: [doubt] });
  const [deployment] = deployments;
  const complete = reads.every((operation) => cells.some((cell) => cell.operation === operation && cell.state === "complete"));
  const readAll = complete && ![node, ...deployments].some(({ ref }) => graph.gapsOf(ref).some((gap) => reads.includes(gap.operation ?? "")));
  if (deployment === undefined || deployments.length > 1) return nothing("active_version_unknown");

  if (node.kind === "pages_project") {
    // Pages names its production deployment itself.
    const commit = text(deployment.attrs["commit"]);
    const doubts: ServingDoubt[] = [...(readAll ? [] : ["versions_not_fully_read" as const]), ...(commit === null ? ["build_link_missing" as const] : [])];
    const failed = deployment.attrs["skipped"] === true || deployment.attrs["environment"] === "preview" || (deployment.attrs["status"] !== null && deployment.attrs["status"] !== undefined && deployment.attrs["status"] !== "success");
    return failed ? nothing("active_version_unknown") : { active: [{ ref: deployment.ref, number: null, commit, percentage: 100 }], newest: null, doubts };
  }
  if (!readAll) return nothing("versions_not_fully_read");
  const numbers = versions.map(numberOf);
  const max = numbers.reduce<number>((best, number) => number === null ? best : Math.max(best, number), -Infinity);
  const newest = numbers.includes(null) || numbers.indexOf(max) < 0 || numbers.indexOf(max) !== numbers.lastIndexOf(max)
    ? null : versions[numbers.indexOf(max)]!.ref;
  const shares = graph.edges(deployment.ref, "out", "activates");
  const ownVersions = new Set(versions.map((version) => version.ref));
  const percentages = shares.map((edge) => edge.attrs["percentage"]);
  if (shares.some((edge) => !ownVersions.has(edge.to)) || new Set(shares.map((edge) => edge.to)).size !== shares.length ||
    percentages.some((value) => typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > 100) ||
    graph.unresolvedFrom(deployment.ref).some((item) => item.edge === "activates")) return nothing("active_version_unknown", newest);
  const total = (percentages as number[]).reduce((sum, value) => sum + value, 0);
  if (Math.abs(total - 100) > 0.01) return nothing("active_version_unknown", newest);
  const active = shares.filter((edge) => edge.attrs["percentage"] !== 0).map((edge): ServingVersion => {
    const version = graph.node(edge.to) as ResourceNode;
    return { ref: version.ref, number: numberOf(version), commit: text(version.attrs["commit"]), percentage: Number(edge.attrs["percentage"]) };
  }).sort((a, b) => b.percentage - a.percentage || (b.number ?? 0) - (a.number ?? 0));
  const doubts: ServingDoubt[] = [];
  if (active.length > 1) doubts.push("several_active_versions");
  if (newest === null || !active.some((version) => version.ref === newest)) doubts.push("active_version_not_newest");
  if (active.some((version) => version.commit === null)) doubts.push("build_link_missing");
  return { active, newest, doubts };
}

/** What a plan or a review can cite about one resource. Refs are for the host: a caller gets its own handles. */
export interface ResourceEvidence {
  readonly ref: Ref;
  readonly state: "present" | "absent" | "unknown" | "not_recorded";
  readonly snapshot: string | null;
  readonly chain: string | null;
  readonly version: number | null;
  readonly observedAt: string | null;
  /** True when the reading is too old to act on. */
  readonly expired: boolean;
  /** Digest of the configuration, and how many different ones were recorded until then. */
  readonly configuration: string | null;
  readonly revision: number | null;
  readonly serving: Serving | null;
  /** True only for a present, current resource where it is known what serves. A missing commit stays in `serving.doubts`. */
  readonly usable: boolean;
}

export function resourceEvidence(history: Pick<History, "stateAt" | "revisionOf" | "versionAt" | "servingEvidenceAt">, ref: Ref, at: string): ResourceEvidence {
  const state = history.stateAt(ref, at);
  const { basis } = state;
  const node = state.status === "present" ? state.node : null;
  const runs = node !== null && (node.kind === "worker" || node.kind === "pages_project");
  const observed = runs ? history.servingEvidenceAt(ref, at) : null;
  // Preflight distinguishes resources that run no code from a Worker or Pages project whose serving evidence failed.
  const serving: Serving | null = runs ? observed?.serving ?? { active: [], newest: null, doubts: ["active_version_unknown"] } : null;
  const expired = ("expired" in state && state.expired) || observed?.expired === true;
  return {
    ref, state: state.status, snapshot: basis?.snapshot ?? null, version: basis?.version ?? null, chain: history.versionAt(at)?.chain ?? null,
    observedAt: observed?.observedAt ?? ("observedAt" in state ? state.observedAt : null), expired, configuration: node?.revision ?? null, revision: node === null ? null : history.revisionOf(ref, at), serving,
    usable: node !== null && !expired && (!runs || (serving !== null && serving.active.length > 0 && !serving.doubts.includes("versions_not_fully_read"))),
  };
}
