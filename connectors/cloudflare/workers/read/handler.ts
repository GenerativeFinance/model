/**
 * `cf_worker_source`: does the deployed Worker consist of exactly the modules of a reviewed build?
 *
 * The connector replaces every module with its digest before this code runs (`transport/providers/rest.ts`), so there is
 * no source here to leak, and no artifact to offer. Reading source is its own permission: the tool has privilege `S`,
 * and policy maps it to `read_source`. A caller who may inspect a Worker's metadata may not call it.
 */
import { evidenceOf, indexed, isStale, type CallScope, type HandlerOptions } from "../../inventory/handlers.ts";
import { Locator, type HandleBinding } from "../../inventory/identities.ts";
import type { ResourceGraph } from "../../inventory/graph.ts";
import type { Scope } from "../../inventory/scope.ts";
import type { ResourceNode } from "../../inventory/types.ts";
import { moduleSetDigest } from "./source.ts";

/** A build that a person reviewed, as the host's release records state it. */
export interface ReviewedBuild {
  /** Module name to SHA-256 of its exact bytes. */
  readonly modules: Readonly<Record<string, string>>;
  /** Commit it was built from, if the record says. */
  readonly commit: string | null;
}

const VERSION_READS: readonly string[] = ["workers.versions", "workers.deployments"];

export interface SourceHandlerOptions extends HandlerOptions {
  /**
   * The reviewed build of this Worker with this revision, or null when no record exists. The revision is the build's
   * `moduleSetDigest`, so a record cannot claim another one.
   */
  readonly reviewed: (worker: HandleBinding, revision: string) => ReviewedBuild | null | Promise<ReviewedBuild | null>;
}

type Json = null | boolean | number | string | readonly Json[] | { readonly [key: string]: Json };
interface SourceScope extends Omit<CallScope, "slice"> {
  readonly gateway: { read(operationId: string, input: { readonly target: never }): Promise<{ readonly value: unknown; readonly gaps: readonly string[] }> };
}

const DIGEST = /^[0-9a-f]{64}$/u;
/** The name that the connector gives to an answer without parts. The provider sends no module name with it. */
const UNNAMED = "body";

export function workerSourceHandler(options: SourceHandlerOptions) {
  return {
    cf_worker_source: async (input: { readonly profile: string; readonly env: string; readonly expectedRevision: string }, scope: SourceScope) => {
      const [worker] = scope.targets;
      if (worker === undefined || worker.kind !== "worker") throw options.failure("resource_not_assigned");
      const build = await options.reviewed(worker, input.expectedRevision);
      const repoDigest = build === null ? null : moduleSetDigest(build.modules);
      // The record store answered with something other than what was asked for.
      if (repoDigest !== null && repoDigest !== input.expectedRevision) throw options.failure("dependency_failed");

      const { value, gaps } = await scope.gateway.read("workers.scripts.content", { target: worker as never });
      const deployed = modulesOf(value) ?? (() => { throw options.failure("provider_schema_changed"); })();
      const [only, ...others] = Object.keys(build?.modules ?? {});
      const [part, ...rest] = Object.keys(deployed);
      // One module without a name can only be compared by content, and only with a build that has one module.
      const unnamed = part === UNNAMED && rest.length === 0 && only !== undefined && others.length === 0;
      const contentDigest = moduleSetDigest(unnamed ? { [only]: deployed[UNNAMED] as string } : deployed);

      const found = new Set(gaps);
      if (build === null) found.add("reviewed_build_unknown");
      const stored = options.load(scope.context.project, input.env);
      const evidence: string[] = [];
      if (stored === null || stored.snapshot.project !== scope.context.project || stored.scope.project !== scope.context.project) found.add("deployment_not_scanned");
      else {
        const { graph, oldest } = indexed(stored.snapshot);
        evidence.push(evidenceOf(stored.snapshot));
        if (isStale(oldest, scope.clock.now(), options.maxAgeMs)) found.add("snapshot_stale");
        for (const code of serving(graph, stored.scope, worker, build?.commit ?? null)) found.add(code);
      }
      return {
        // Without a review there is nothing to match, whatever the caller expected.
        data: { contentDigest, repoDigest, match: repoDigest !== null && contentDigest === repoDigest, restrictedArtifact: null },
        coverage: { complete: found.size === 0, gaps: [...found].sort(), nextCursor: null },
        evidence,
        revision: contentDigest,
      };
    },
  };
}

function modulesOf(value: unknown): Readonly<Record<string, string>> | null {
  if (!Array.isArray(value) || value.length === 0) return null;
  const modules = new Map<string, string>();
  for (const part of value as readonly Json[]) {
    if (typeof part !== "object" || part === null || Array.isArray(part)) return null;
    const { name, contentDigest } = part as Readonly<Record<string, Json>>;
    // Two parts with one name would leave open which of them runs.
    if (typeof name !== "string" || typeof contentDigest !== "string" || !DIGEST.test(contentDigest) || modules.has(name)) return null;
    modules.set(name, contentDigest);
  }
  return Object.fromEntries(modules);
}

/**
 * What keeps the answer from being about the code that users reach. The provider does not say whether a download is the
 * active version or the newest upload, so the two must be one version, and that version must come from the reviewed commit.
 */
function serving(graph: ResourceGraph, scope: Scope, worker: HandleBinding, commit: string | null): readonly string[] {
  const { node } = new Locator(graph, scope).locate(worker);
  const [deployment] = node === null ? [] : graph.neighbours(node.ref, "out", "serves_via");
  if (node === null || deployment === undefined) return ["active_version_unknown"];
  // A version or deployment that was not read could be the one that serves.
  const own = new Set([node.ref, deployment.ref]);
  const { cells, gaps } = graph.snapshot;
  const complete = VERSION_READS.every((operation) => cells.some((cell) => cell.operation === operation && cell.parent === node.ref && cell.state === "complete"));
  if (!complete || gaps.some((gap) => gap.subject !== null && own.has(gap.subject) && VERSION_READS.includes(gap.operation ?? ""))) return ["versions_not_fully_read"];
  const active = graph.edges(deployment.ref, "out", "activates").filter((edge) => edge.attrs["percentage"] !== 0).map((edge) => graph.node(edge.to) as ResourceNode);
  const unresolved = graph.snapshot.unresolved.some((item) => item.from === deployment.ref && item.edge === "activates");
  const share = graph.edges(deployment.ref, "out", "activates").reduce((sum, edge) => sum + Number(edge.attrs["percentage"]), 0);
  if (active.length === 0 || unresolved || share !== 100) return ["active_version_unknown"];
  if (active.length > 1) return ["several_active_versions"];
  const number = (version: ResourceNode): number => (typeof version.attrs["number"] === "number" ? version.attrs["number"] : Number.NaN);
  const version = active[0] as ResourceNode;
  const newest = Math.max(...graph.neighbours(node.ref, "out", "has_version").map(number));
  if (!(number(version) === newest)) return ["active_version_not_newest"];
  const deployed = version.attrs["commit"];
  if (typeof deployed !== "string" || commit === null) return ["build_link_missing"];
  return deployed === commit ? [] : ["build_commit_differs"];
}
