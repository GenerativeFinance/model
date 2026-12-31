// Checks for deploying a Worker and for returning to an earlier version.
import type { ChangePlan, Inventory, PlannedChange, Version } from "../plans/plan.ts";
import type { Preflight } from "../plans/validate.ts";
import { appliedNames, historyKnown, schemaFit } from "../changes/state/migrations.ts";
import type { MigrationJournal } from "../changes/state/migrations.ts";
import { same, sha256 } from "../plans/core.ts";
import type { Json } from "../plans/core.ts";
import { readWranglerConfig } from "../plans/imports.ts";
import { targetOf } from "./compose.ts";
import type { Target } from "./compose.ts";
import type { Built, Manifest } from "./manifest.ts";

export interface ReleaseContext {
  /** The manifest whose bytes `verifyManifest` accepted, or null when nothing was verified. */
  readonly verified: Manifest | null;
  /**
   * The configurations that the manifest covers, and the `--env` that they were built for. With them the bindings of the
   * plan are compared with the built ones. A host that uses `ReleaseBook` has that comparison already, on the bytes it
   * uploads. Any other host has to pass this.
   */
  readonly built?: { readonly configs: readonly Pick<Built, "component" | "config">[]; readonly target: Target };
  readonly journals: Readonly<Record<string, MigrationJournal>>;
  /** Versions that a job of ours read back in full. Any other version is not a known good one. */
  readonly knownGood: ReadonlySet<string>;
}

interface Deploy {
  readonly worker: string;
  readonly sourceSha?: string;
  readonly bundleDigest: string;
  readonly configDigest: string;
  readonly bindings: Version["bindings"];
  readonly lifecycleDigest: string | null;
  readonly databases: Version["databases"];
  readonly traffic: readonly number[];
}
interface WorkerState {
  readonly worker: string;
  readonly active: readonly { readonly version: string; readonly percent: number }[];
  readonly lifecycleDigest: string | null;
}

export function releasePreflight(context: ReleaseContext): Preflight {
  return (change, plan, inventory) => {
    if (change.kind !== "worker" || (change.action !== "deploy" && change.action !== "rollback") || change.expected === null) return [];
    const state = change.expected.state as unknown as WorkerState;
    if (change.action === "rollback") return rollbackProblems(change, state, inventory, context, plan);
    const wanted = change.desired as unknown as Deploy;
    const found: string[] = [];
    if (context.verified === null || plan.artifactDigest === null) found.push("artifact_not_verified");
    else if (context.verified.manifest_digest !== plan.artifactDigest ||
      (wanted.sourceSha !== undefined && wanted.sourceSha !== context.verified.source_sha)) found.push("artifact_differs");
    else if (context.verified.environment !== plan.environment) found.push("artifact_other_environment");
    else {
      // One manifest is one release: all of its components, in its order.
      const planned = plan.changes.filter((item) => item.kind === "worker" && item.action === "deploy").map((item) => (item.desired as unknown as Deploy).worker);
      if (planned.join("\n") !== context.verified.components.map((item) => item.worker).join("\n")) found.push("release_incomplete_or_reordered");
      const part = context.verified.components.find((item) => item.worker === wanted.worker);
      if (part?.bundle_sha256 !== wanted.bundleDigest || part.config_sha256 !== wanted.configDigest) found.push("artifact_differs");
      else if (context.built !== undefined) {
        // What the reviewer reads in the plan has to be what the built configuration says.
        const bytes = context.built.configs.find((item) => item.component === part.component)?.config;
        const built = bytes === undefined || sha256(bytes) !== part.config_sha256 ? null : readWranglerConfig(new TextDecoder().decode(bytes), targetOf(context.built.target, part.component));
        if (built === null) found.push("artifact_not_verified");
        else if (!same(built.bindings as unknown as Json, wanted.bindings as unknown as Json) || built.lifecycleDigest !== wanted.lifecycleDigest) found.push("artifact_differs");
      }
    }
    if (wanted.worker !== state.worker) found.push("artifact_other_worker");
    if (wanted.traffic.at(-1) !== 100 || wanted.traffic.some((share, index) => index > 0 && share <= wanted.traffic[index - 1]!)) found.push("traffic_invalid");
    if (plan.environment === "prod" && wanted.traffic.length < 2) found.push("traffic_not_gradual");
    if (state.active.length !== 1 || state.active[0]!.percent !== 100) found.push("split_in_progress");
    // Only `wrangler deploy` applies a lifecycle change, and the provider register has no such row.
    if (wanted.lifecycleDigest !== state.lifecycleDigest) found.push("lifecycle_deploy_not_registered");
    found.push(...bindingProblems(wanted.bindings, change, plan.project, plan.environment, plan.changes, inventory));
    found.push(...schemaProblems(wanted, inventory, context.journals, plan));
    return found;
  };
}

function bindingProblems(
  bindings: Version["bindings"], change: PlannedChange, project: string, environment: string,
  planned: readonly PlannedChange[], inventory: Inventory,
): string[] {
  return bindings.flatMap((binding) => {
    if (binding.type === "durable_object") return []; // A class in the Worker itself. The lifecycle check covers it.
    const kind = binding.type === "service" ? "worker" : binding.type;
    const seen = inventory.named(kind, binding.target);
    if (seen === null) return ["binding_missing"];
    if (seen.project !== project) return ["binding_foreign"];
    if (seen.environment !== environment) return ["binding_other_environment"];
    const placed = change.region === "eu" || change.region === "us";
    if (placed && ["d1_database", "r2_bucket"].includes(kind) && seen.region !== change.region) return ["binding_other_region"];
    const alsoPlanned = planned.some((item) => item.ref === seen.ref && item.ref !== change.ref);
    return alsoPlanned && !change.dependsOn.includes(seen.ref) ? ["dependency_not_listed"] : [];
  });
}

function schemaProblems(
  { bindings, databases }: Pick<Version, "bindings" | "databases">, inventory: Inventory,
  journals: ReleaseContext["journals"], scope: Pick<ChangePlan, "project" | "environment">,
): string[] {
  const found: string[] = [];
  for (const binding of bindings) {
    if (binding.type !== "d1_database") continue;
    const target = inventory.named("d1_database", binding.target);
    if (target !== null && !databases.some((need) => need.ref === target.ref)) found.push("database_undeclared");
  }
  return [...found, ...databases.flatMap((need) => {
    const seen = inventory.observe(need.ref);
    const journal = journals[need.ref];
    if (seen === null || seen.kind !== "d1_database") return ["binding_missing"];
    if (seen.project !== scope.project) return ["binding_foreign"];
    if (seen.environment !== scope.environment) return ["binding_other_environment"];
    if (journal === undefined) return ["migration_files_missing"];
    if ((need.position === 0 ? null : need.journalDigest) !== (journal.prefixes[need.position] ?? null)) return ["migration_digest_mismatch"];
    if (!historyKnown(seen.state)) return ["migration_state_unknown"];
    const applied = appliedNames(seen.state);
    if (applied.some((item, index) => item !== journal.migrations[index]?.name)) return ["migration_history_diverged"];
    const fit = schemaFit(journal, need.position, applied.length);
    return fit === "fits" ? [] : [fit];
  })];
}

/** Moving traffic back is safe only when everything the old code needs is still there. It restores no data either way. */
function rollbackProblems(change: PlannedChange, state: WorkerState, inventory: Inventory, context: ReleaseContext, plan: ChangePlan): string[] {
  const wanted = change.desired as { worker: string; version: string };
  const versions = inventory.versions(change.ref);
  const at = versions.findIndex((item) => item.version === wanted.version);
  if (wanted.worker !== state.worker) return ["artifact_other_worker"];
  if (at === -1) return ["rollback_version_missing"];
  const target = versions[at]!;
  const serving = state.active.map((item) => versions.findIndex((version) => version.version === item.version));
  const found: string[] = [];
  // A version in use that nobody can show may have changed anything on the way. Then every listed version counts as between.
  if (serving.length === 0 || serving.includes(-1)) found.push("version_evidence_missing");
  const newest = Math.max(0, Math.min(...serving));
  if (at >= 100) found.push("rollback_version_too_old");
  if (state.active.length === 1 && state.active[0]!.version === wanted.version) found.push("rollback_already_active");
  if (!context.knownGood.has(wanted.version)) found.push("rollback_version_never_verified");
  if (target.contradicted === true) found.push("version_evidence_missing");
  const between = versions.slice(Math.min(newest, at), Math.max(newest, at) + 1);
  if (state.lifecycleDigest !== target.lifecycleDigest || between.some((item) => item.lifecycleDigest !== target.lifecycleDigest)) found.push("lifecycle_incompatible");
  // The provider asks for a force flag here. This connector has none.
  if (between.some((item) => item.secretRevision !== target.secretRevision)) found.push("secret_changed_since");
  // These are existing bindings to resources that stay in place during a traffic rollback.
  found.push(...bindingProblems(target.bindings, change, plan.project, plan.environment, [], inventory));
  found.push(...schemaProblems(target, inventory, context.journals, plan));
  const moved = target.databases.some((need) => appliedNames(inventory.observe(need.ref)?.state ?? null).length !== need.position);
  if (moved && plan.recovery.dataRecoveryPlan === null) found.push("data_recovery_plan_missing");
  return found;
}
