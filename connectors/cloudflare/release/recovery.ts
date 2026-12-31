// Proposes how to get back after a job that did not end well. It returns a request for a new plan and approves nothing.
import { Refusal } from "../plans/core.ts";
import type { Json, JsonObject } from "../plans/core.ts";
import { compilePlan, intact, stateDigest } from "../plans/plan.ts";
import type { ChangePlan, ChangeRequest, Inventory } from "../plans/plan.ts";
import { lookup } from "../plans/catalogue.ts";
import { validatePlan } from "../plans/validate.ts";
import type { HostPolicy, Validation } from "../plans/validate.ts";
import { storagePreflight } from "../changes/state/resources.ts";
import { edgePreflight } from "../changes/protected/edge.ts";
import { releasePreflight } from "./preflight.ts";
import type { ReleaseContext } from "./preflight.ts";
import type { Report } from "./engine.ts";

export interface RecoveryProposal {
  /** Null when nothing can be put back by a plan of this connector. */
  readonly changes: readonly ChangeRequest[];
  /** New resources. They stay until a person decides, because deleting one is never automatic. */
  readonly leftInPlace: readonly string[];
  /** What a person has to settle first, with the reason. */
  readonly manual: readonly { readonly change: string; readonly reason: string }[];
  readonly restoresData: false;
}

export function proposeRecovery(plan: ChangePlan, report: Report, inventory: Inventory): RecoveryProposal {
  if (report.job !== plan.planDigest) throw new Refusal("recovery_other_plan", "the report belongs to another plan");
  if (!["failed", "halted", "unknown_effect"].includes(report.state)) throw new Refusal("recovery_not_needed", "this job did not end in a state to recover from");
  const changes: ChangeRequest[] = [];
  const leftInPlace: string[] = [];
  const manual: { change: string; reason: string }[] = [];
  const unsure = new Set(report.unresolved.map((item) => item.split(" ")[0]!));
  // The last change goes back first, because it may depend on the ones before it.
  for (const change of [...plan.changes].reverse()) {
    const seen = inventory.observe(change.ref);
    const landed = report.landed.findLast((item) => item.change === change.ref);
    if (unsure.has(change.ref)) {
      manual.push({ change: change.ref, reason: "effect_unknown" });
      continue;
    }
    if (landed === undefined) continue;
    if (change.action === "create") {
      leftInPlace.push(change.ref);
      continue;
    }
    if (seen === null || change.expected === null) {
      manual.push({ change: change.ref, reason: "resource_gone" });
      continue;
    }
    if (seen.identity !== change.expected.identity || seen.project !== plan.project ||
      seen.environment !== plan.environment || seen.manager !== plan.manager || seen.kind !== change.kind) {
      manual.push({ change: change.ref, reason: "target_changed" });
      continue;
    }
    const base = { ref: change.ref, kind: change.kind, baseDigest: stateDigest(seen), region: null, dependsOn: [], estimate: change.estimate, restore: null, retention: null };
    const before = change.expected.state as JsonObject;
    if (change.kind === "worker" && change.action !== "configure") {
      const active = before["active"] as readonly { version: string; percent: number }[];
      const now = (seen.state as JsonObject)["active"] as readonly { version: string; percent: number }[];
      if (active.length !== 1 || active[0]!.percent !== 100) {
        manual.push({ change: change.ref, reason: "previous_traffic_not_representable" });
        continue;
      }
      const previous = active[0]!.version;
      if (now.length === 1 && now[0]!.version === previous && now[0]!.percent === 100) continue; // An upload alone serves nobody.
      if (landed.observedDigest !== base.baseDigest) {
        manual.push({ change: change.ref, reason: "recovery_state_changed_or_unverified" });
        continue;
      }
      const versions = inventory.versions(change.ref);
      if (now.length === 0 || !versions.some((version) => version.version === previous && version.contradicted !== true) ||
        now.some((part) => !versions.some((version) => version.version === part.version))) {
        manual.push({ change: change.ref, reason: "version_evidence_missing" });
        continue;
      }
      changes.push({ ...base, action: "rollback", desired: { worker: before["worker"]!, version: previous } });
      continue;
    }
    if (change.recovery.strategy !== "restore_before_image") {
      manual.push({ change: change.ref, reason: change.recovery.strategy });
      continue;
    }
    if (landed.observedDigest !== base.baseDigest) {
      manual.push({ change: change.ref, reason: "recovery_state_changed_or_unverified" });
      continue;
    }
    if (change.kind === "queue" && Number(before["retentionSeconds"]) < Number((seen.state as JsonObject)["retentionSeconds"])) {
      manual.push({ change: change.ref, reason: "retention_recovery_requires_review" });
      continue;
    }
    const wanted = Object.keys(change.desired as JsonObject);
    const image: Json = change.kind === "ruleset"
      ? { ...before, version: (seen.state as JsonObject)["version"]! }
      : Object.fromEntries(wanted.map((key) => [key, before[key] ?? null]));
    lookup(change.kind, change.action);
    changes.push({ ...base, action: change.action, desired: image });
  }
  const held = new Set([...manual.map((item) => item.change), ...leftInPlace]);
  const blocked = new Set<string>();
  for (const change of [...plan.changes].reverse()) {
    if (held.has(change.ref) || blocked.has(change.ref)) for (const ref of change.dependsOn) blocked.add(ref);
  }
  const available = changes.filter((change) => {
    if (!blocked.has(change.ref)) return true;
    manual.push({ change: change.ref, reason: "dependent_recovery_unresolved" });
    return false;
  });
  return { changes: withRecoveryDependencies(plan, available), leftInPlace: leftInPlace.reverse(), manual, restoresData: false };
}

/** Preserve reverse edges through recompilation, even through a change that needs no recovery. */
export function withRecoveryDependencies<T extends { readonly ref: string }>(plan: ChangePlan, changes: readonly T[]): readonly (T & Pick<ChangeRequest, "dependsOn">)[] {
  const forwards = new Map<string, Set<string>>();
  for (const change of [...plan.changes].reverse()) {
    const above = forwards.get(change.ref) ?? [];
    for (const ref of change.dependsOn) {
      const children = forwards.get(ref) ?? new Set<string>();
      children.add(change.ref);
      for (const child of above) children.add(child);
      forwards.set(ref, children);
    }
  }
  const refs = new Set(changes.map((change) => change.ref));
  return changes.map((change) => ({ ...change, dependsOn: [...(forwards.get(change.ref) ?? [])].filter((ref) => refs.has(ref)).sort() }));
}

export interface RecoveryReview {
  readonly proposal: RecoveryProposal;
  readonly plan: ChangePlan | null;
  readonly validation: Validation | null;
}

/** Compile a fresh advisory plan and validate the chosen versions against the host's current evidence. */
export function reviewRecovery(
  failed: ChangePlan, report: Report, inventory: Inventory, context: {
    readonly release: ReleaseContext;
    readonly policy: HostPolicy;
    readonly now: string;
    readonly expiresAt: string;
    readonly dataRecoveryPlan: string | null;
  },
): RecoveryReview {
  intact(failed);
  const proposal = proposeRecovery(failed, report, inventory);
  if (proposal.changes.length === 0 || proposal.manual.length > 0) return { proposal, plan: null, validation: null };
  const { project, environment, account, actor, manager, cost } = failed;
  const plan = compilePlan({
    project, environment, account, actor, manager, source: { kind: "manual", digest: null }, artifactDigest: null,
    costCeilingMicrousd: cost.ceilingMicrousd, dataRecoveryPlan: context.dataRecoveryPlan, createdAt: context.now,
    expiresAt: context.expiresAt, changes: proposal.changes,
  }, inventory);
  const validation = validatePlan(plan, inventory, context.policy, context.now, [releasePreflight(context.release), storagePreflight, edgePreflight]);
  return { proposal, plan: validation.valid ? plan : null, validation };
}
