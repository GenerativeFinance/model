// Compares a plan with the world as it is now and with what the host allows. It lists every blocker and writes nothing.
import { intact, stateDigest } from "./plan.ts";
import type { ChangePlan, Inventory, PlannedChange } from "./plan.ts";
import { byCodePoint, digest } from "./core.ts";

/** Set by the host, never by a request. An empty `enabled` list refuses everything. */
export interface HostPolicy {
  readonly project: string;
  readonly environment: string;
  readonly account: string;
  readonly managers: readonly string[];
  readonly regions: readonly string[];
  readonly enabled: readonly string[];
  readonly maxAffected: number;
  readonly maxPlanSeconds: number;
  readonly maxProofAgeSeconds: number;
}

export interface Blocker {
  readonly code: string;
  readonly change: string | null;
}

export interface Preflight {
  (change: PlannedChange, plan: ChangePlan, inventory: Inventory, now: string, policy: HostPolicy): readonly string[];
}

export interface Validation {
  readonly planDigest: string;
  readonly valid: boolean;
  readonly blockers: readonly Blocker[];
  readonly currentDigest: string;
  readonly blastRadius: readonly string[];
  readonly checks: number;
}

const PLACED = new Set(["d1_database", "r2_bucket"]);

export function validatePlan(plan: ChangePlan, inventory: Inventory, policy: HostPolicy, now: string, preflights: readonly Preflight[]): Validation {
  intact(plan);
  const blockers: Blocker[] = [];
  const block = (code: string, change: string | null = null): void => void blockers.push({ code, change });
  if (plan.project !== policy.project) block("wrong_project");
  if (plan.environment !== policy.environment) block("wrong_environment");
  if (plan.account !== policy.account) block("wrong_account");
  if (!policy.managers.includes(plan.manager)) block("manager_not_allowed");
  if (now < plan.createdAt) block("plan_from_the_future");
  if (now >= plan.expiresAt) block("plan_expired");
  if (Date.parse(plan.expiresAt) - Date.parse(plan.createdAt) > policy.maxPlanSeconds * 1000) block("plan_lives_too_long");
  if (plan.cost.estimatedMicrousd === null) block("cost_unknown");
  else if (plan.cost.estimatedMicrousd > plan.cost.ceilingMicrousd) block("cost_over_ceiling");
  if (plan.affected.length > policy.maxAffected) block("blast_radius_too_large");
  const current = plan.changes.map((change) => {
    const seen = inventory.observe(change.ref);
    if (!policy.enabled.includes(`${change.kind}.${change.action}`)) block("operation_disabled", change.ref);
    if (change.expected === null && seen !== null) block("already_exists", change.ref);
    if (change.expected !== null && seen === null) block("target_missing", change.ref);
    if (seen !== null && change.expected !== null) {
      if (seen.project !== plan.project) block("wrong_project", change.ref);
      if (seen.environment !== plan.environment) block("wrong_environment", change.ref);
      if (seen.manager !== plan.manager) block("other_owner", change.ref);
      if (seen.identity !== change.expected.identity) block("alias_changed", change.ref);
      // A revision that moved without a visible difference still means that somebody else was here.
      if (stateDigest(seen) !== change.expected.digest || seen.revision !== change.expected.revision) block("remote_changed", change.ref);
    }
    if (PLACED.has(change.kind) && change.action === "create") {
      const wanted = (change.desired as { region?: string } | null)?.region;
      if (wanted === undefined || !policy.regions.includes(wanted) || change.region !== wanted) block("region_not_allowed", change.ref);
    } else if (change.region !== null && !policy.regions.includes(change.region)) block("region_not_allowed", change.ref);
    for (const preflight of preflights) preflight(change, plan, inventory, now, policy).forEach((code) => block(code, change.ref));
    return { ref: change.ref, digest: seen === null ? null : stateDigest(seen) };
  });
  const unique = new Map(blockers.map((item) => [`${item.change ?? ""} ${item.code}`, item]));
  const ordered = [...unique.entries()].sort(([a], [b]) => byCodePoint(a, b)).map(([, item]) => item);
  return {
    planDigest: plan.planDigest, valid: ordered.length === 0, blockers: ordered,
    currentDigest: digest(current), blastRadius: plan.affected, checks: preflights.length,
  };
}
