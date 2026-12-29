// Joins Session C's inventory with this connector's own records of versions, in the shape that plans read. It reads only
// what it is given. The provider names its versions but not what is in them, so a version without a record stays unknown.
import { Refusal } from "../plans/core.ts";
import type { Json, JsonObject } from "../plans/core.ts";
import type { Inventory, Observed, Version } from "../plans/plan.ts";
import type { Preflight } from "../plans/validate.ts";
import type { MigrationJournal } from "../changes/state/migrations.ts";
import { shortfalls } from "../inventory/coverage.ts";
import { InventoryError } from "../inventory/errors.ts";
import type { ResourceGraph } from "../inventory/graph.ts";
import { servingOf } from "../inventory/serving.ts";
import type { ResourceEvidence } from "../inventory/serving.ts";
import { Locator } from "../inventory/identities.ts";
import type { HandleBinding, PlanResource } from "../inventory/identities.ts";
import { refFor } from "../inventory/identity.ts";
import type { Scope } from "../inventory/scope.ts";
import type { ResourceNode } from "../inventory/types.ts";
import { versionRef } from "./live.ts";

export const VERSION_EVIDENCE = "gefi.cloudflare.version-evidence.d1";

/** Written when an upload was answered, or by a host that compared a reviewed build byte by byte. */
export interface VersionEvidence extends Omit<Version, "secretRevision"> {
  readonly contract: typeof VERSION_EVIDENCE;
  readonly ref: string;
  /** The upload from which this one took over its secrets. Two versions with one origin have the same secrets. */
  readonly origin: string;
  readonly sourceSha: string;
  readonly manifestDigest: string;
  readonly plan: string;
}

export interface JoinSource {
  /** Session C's `planInventory` over the same graph. */
  readonly resources: { observe(ref: string): PlanResource | null; named(kind: string, name: string): PlanResource | null };
  readonly graph: ResourceGraph;
  readonly scope: Scope;
  readonly bindings: readonly HandleBinding[];
  /** The provider's names of the versions of a Worker. The graph holds only handles that cannot be turned back. */
  readonly versionIds: (ref: string) => readonly string[];
  readonly evidence: (version: string) => VersionEvidence | null;
  readonly journals: Readonly<Record<string, MigrationJournal>>;
  readonly now: () => string;
  readonly maxAgeSeconds: number;
}

/** Why the versions of a Worker cannot all be shown. */
export type VersionGap =
  | "versions_not_read_in_full" | "version_order_unknown" | "version_not_named" | "serving_unknown"
  | "version_evidence_missing" | "version_evidence_of_other_worker" | "version_evidence_differs_from_source";

export interface Joined extends Inventory {
  /** Reasons, newest version first. `versions` stops before the first version that has one. */
  gaps(ref: string): readonly VersionGap[];
  /** Every version by name, newest first, also those that nobody can show. */
  names(ref: string): readonly string[];
}

interface Line {
  readonly name: string | null;
  readonly node: ResourceNode;
  readonly evidence: VersionEvidence | null;
  readonly gap: VersionGap | null;
}

export function joinInventory(source: JoinSource): Joined {
  const { resources, graph, scope, bindings, evidence } = source;
  const locator = new Locator(graph, scope);
  const bindingOf = (ref: string): HandleBinding => {
    const found = bindings.filter((item) => item.ref === ref);
    if (found.length !== 1) throw new Refusal("target_missing", "the reference is not assigned exactly once");
    return found[0]!;
  };
  const fresh = (node: ResourceNode): void => {
    const age = Date.parse(source.now()) - Date.parse(node.provenance.observedAt);
    // A time in the future is no better than an old one.
    if (!(age >= 0 && age <= source.maxAgeSeconds * 1000)) throw new Refusal("inventory_stale", "the snapshot is too old to plan with");
  };
  const nodeOf = (ref: string): ResourceNode => {
    const { node } = locator.locate(bindingOf(ref));
    if (node === null) throw new Refusal("target_missing", "the snapshot does not show the resource");
    fresh(node);
    return node;
  };

  const read = (ref: string): { readonly lines: readonly Line[]; readonly serving: readonly { version: string; percent: number }[] | null; readonly whole: VersionGap | null } => {
    const worker = nodeOf(ref);
    const binding = bindingOf(ref);
    const names = new Map(source.versionIds(ref).map((id) => [
      refFor({ project: scope.project, env: worker.env, account: worker.account, zone: null, kind: "version", identity: "provider", id }), versionRef(binding, id),
    ]));
    const nodes = graph.neighbours(worker.ref, "out", "has_version");
    nodes.forEach(fresh);
    const numbers = nodes.map((node) => node.attrs["number"]);
    const missing = shortfalls(graph.snapshot, "version", worker.account).some((item) => item.subject === null || item.subject === worker.ref);
    const whole = missing || nodes.length === 0 ? "versions_not_read_in_full" as const
      : new Set(numbers).size !== numbers.length || numbers.some((item) => typeof item !== "number") ? "version_order_unknown" as const : null;
    const lines = [...nodes].sort((a, b) => Number(b.attrs["number"]) - Number(a.attrs["number"])).map((node): Line => {
      const name = names.get(node.ref) ?? null;
      const found = name === null ? null : evidence(name);
      const commit = node.attrs["commit"];
      const gap = name === null ? "version_not_named"
        : found === null ? "version_evidence_missing"
          : found.contract !== VERSION_EVIDENCE || found.version !== name || found.ref !== ref ? "version_evidence_of_other_worker"
            // The provider repeats the commit that an upload claimed. It proves nothing, but a different one is a contradiction.
            : typeof commit === "string" && commit !== found.sourceSha ? "version_evidence_differs_from_source" : null;
      return { name, node, evidence: gap === null ? found : null, gap };
    });
    // Session C decides what serves. `active` is empty when that is not known.
    const shares = servingOf(graph, worker.ref).active.map(({ ref: one, percentage }) => ({ version: lines.find((item) => item.node.ref === one)?.name ?? null, percent: percentage }));
    const known = shares.length > 0 && shares.every((item) => item.version !== null);
    return { lines, whole, serving: known ? (shares as { version: string; percent: number }[]).sort((a, b) => b.percent - a.percent || (a.version < b.version ? -1 : 1)) : null };
  };

  const gaps = (ref: string): readonly VersionGap[] => {
    const { lines, whole, serving } = read(ref);
    return [...new Set([...(whole === null ? [] : [whole]), ...(serving === null ? ["serving_unknown" as const] : []), ...lines.flatMap((line) => line.gap ?? [])])];
  };
  /** Up to the first version that nobody can show. What lies behind it cannot be reached safely either. */
  const versions = (ref: string): readonly Version[] => {
    const { lines, whole } = read(ref);
    if (whole !== null) return [];
    const end = lines.findIndex((line) => line.gap !== null);
    const shown = lines.slice(0, end === -1 ? lines.length : end).map((line) => line.evidence!);
    const origins = [...new Set(shown.map((item) => item.origin))].reverse();
    return shown.map(({ version, bundleDigest, configDigest, lifecycleDigest, bindings: bound, databases, origin, contradicted }) =>
      ({ version, bundleDigest, configDigest, lifecycleDigest, bindings: bound, databases, secretRevision: origins.indexOf(origin) + 1, ...(contradicted === true ? { contradicted } : {}) }));
  };

  /** Fields that the snapshot does not have are left out. `evidencePreflight` refuses a change that needs one of them. */
  const stateOf = (seen: PlanResource): Json => {
    const { state } = seen;
    const pick = (fields: Readonly<Record<string, Json | undefined>>): JsonObject =>
      Object.fromEntries(Object.entries(fields).filter((item): item is [string, Json] => item[1] !== undefined && item[1] !== null));
    const label = bindingOf(seen.ref);
    switch (seen.kind) {
      case "worker": {
        const { serving } = read(seen.ref);
        const active = serving === null ? null : versions(seen.ref).find((item) => item.version === serving[0]!.version);
        return {
          ...pick({ worker: label.nativeId, observability: state["observability"], logpush: state["logpush"], active: serving as unknown as Json }),
          // Null means that there is no lifecycle, which is something else than not knowing it.
          ...(active == null ? {} : { lifecycleDigest: active.lifecycleDigest }),
        };
      }
      case "queue": return pick({ name: nodeOf(seen.ref).label, retentionSeconds: state["retention_seconds"], deliveryDelaySeconds: state["delivery_delay"] });
      case "kv_namespace": return pick({ name: nodeOf(seen.ref).label });
      case "worker_route": return pick({ pattern: state["pattern"] });
      case "dns_record": return pick({ name: nodeOf(seen.ref).label, type: state["type"], ttl: state["ttl"], proxied: state["proxied"] });
      case "d1_database": {
        // The snapshot counts what the ledger lists. The names come from the reviewed files, and only when both agree.
        const count = state["migrations_applied"];
        const files = source.journals[seen.ref]?.migrations;
        const agreed = ["current", "pending"].includes(String(state["migration_status"])) && typeof count === "number" && files !== undefined && count <= files.length;
        return pick({
          name: nodeOf(seen.ref).label, region: seen.region, readReplication: state["read_replication"],
          applied: agreed ? files.slice(0, count).map((item) => item.name) : undefined,
        });
      }
      default: throw new Refusal("connector_plan_unsupported", "the snapshot does not hold what a plan needs for this kind");
    }
  };
  const translate = (seen: PlanResource | null): Observed | null => {
    if (seen === null) return null;
    nodeOf(seen.ref);
    return { ...seen, state: stateOf(seen) };
  };
  return {
    observe: (ref) => translate(asked(() => resources.observe(ref))),
    named: (kind, name) => translate(asked(() => resources.named(kind, name))),
    versions, gaps, names: (ref) => read(ref).lines.flatMap((line) => line.name ?? []),
  };
}

/** Session C raises an error for everything that is not known. Here it becomes a refusal with a code of its own. */
function asked<T>(question: () => T): T {
  try {
    return question();
  } catch (error) {
    if (error instanceof InventoryError) throw new Refusal(`inventory_${error.code}`, "the inventory does not answer this");
    throw error;
  }
}

const COMPARED = new Set(["update", "configure"]);

/** Refuses a change whose starting point was not seen in full. It belongs beside the other checks of a host that joins. */
export function evidencePreflight(inventory: Joined): Preflight {
  return (change) => {
    if (change.expected === null) return [];
    const state = change.expected.state as JsonObject;
    if (change.kind === "worker" && ["deploy", "rollback"].includes(change.action)) {
      const fatal = inventory.gaps(change.ref).filter((gap) => ["versions_not_read_in_full", "version_order_unknown", "serving_unknown"].includes(gap));
      const shown = new Set(inventory.versions(change.ref).map((item) => item.version));
      const active = (state["active"] ?? []) as unknown as readonly { version: string }[];
      const needed = [...active.map((item) => item.version), ...(change.action === "rollback" ? [(change.desired as { version: string }).version] : [])];
      return needed.length === 0 || needed.some((version) => !shown.has(version)) ? [...fatal, "version_evidence_missing"] : fatal;
    }
    if (COMPARED.has(change.action) && Object.keys(change.desired as JsonObject).some((name) => !Object.hasOwn(state, name))) return ["state_not_observed"];
    return [];
  };
}

/** Refuses a change of a resource that Session C's history does not call usable at this moment, and says why. */
export function usablePreflight(evidence: (ref: string) => ResourceEvidence): Preflight {
  return (change) => {
    if (change.expected === null) return [];
    const { state, expired, usable, serving } = evidence(change.ref);
    if (usable) return [];
    if (state === "absent") return ["target_missing"];
    if (state !== "present") return ["state_not_observed"];
    const blockers = [...(expired ? ["inventory_stale"] : []), ...(serving === null ? [] : ["serving_unknown"])];
    return blockers.length === 0 ? ["state_not_observed"] : blockers;
  };
}

/** For a host that compared the bytes of an older version with a build that a person reviewed. `complete` is Session C's word for it. */
export function reviewedEvidence(about: Omit<VersionEvidence, "contract" | "origin" | "plan">, source: { readonly match: boolean; readonly complete: boolean; readonly review: string }): VersionEvidence {
  if (!source.match || !source.complete) throw new Refusal("version_evidence_missing", "the running code was not compared in full with the reviewed build");
  // Its secrets came from somewhere else, so it shares an origin with no other version.
  return { ...about, contract: VERSION_EVIDENCE, origin: about.version, plan: source.review };
}

