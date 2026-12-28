// Checks for D1, R2, KV and Queues, and for removing any resource.
import type { Inventory, Observed } from "../../plans/plan.ts";
import type { Json, JsonObject } from "../../plans/core.ts";
import type { Preflight } from "../../plans/validate.ts";
import { appliedNames, historyKnown, restoreProblems } from "./migrations.ts";

const HOLDS_DATA = new Set(["d1_database", "r2_bucket", "kv_namespace", "queue"]);

export const storagePreflight: Preflight = (change, plan, inventory) => {
  const found: string[] = [];
  const desired = change.desired as JsonObject | null;
  if (desired !== null && typeof desired["name"] === "string" && ["d1_database", "r2_bucket", "kv_namespace", "queue"].includes(change.kind)) {
    const holder = inventory.named(change.kind, desired["name"]);
    // An existing name is a conflict even when it is ours: a plan never adopts a resource it did not create.
    if (holder !== null && holder.ref !== change.ref) found.push("name_in_use");
  }
  if (change.kind === "queue" && change.expected !== null && desired !== null) {
    const before = change.expected.state as JsonObject;
    if (Number(desired["retentionSeconds"]) < Number(before["retentionSeconds"]) && plan.recovery.dataRecoveryPlan === null) found.push("data_recovery_plan_missing");
    // A Worker names its queue in its configuration. The next upload would look for the old name.
    if (desired["name"] !== before["name"] && (inventory.observe(change.ref)?.dependents ?? []).length > 0) found.push("still_in_use");
  }
  if (change.kind === "queue_consumer" && desired !== null) {
    const queue = String(desired["queue"]);
    if (desired["deadLetterQueue"] === queue) found.push("dead_letter_loop");
    for (const [key, kind] of [["queue", "queue"], ["worker", "worker"], ["deadLetterQueue", "queue"]] as const) {
      const target = desired[key];
      if (typeof target === "string") found.push(...dependency(target, kind, plan.project, plan.environment, change.dependsOn, plan.changes, inventory));
    }
    if ((inventory.observe(queue)?.dependents ?? []).some((item) => inventory.observe(item)?.kind === "queue_consumer")) found.push("consumer_exists");
  }
  return found;
};

function dependency(
  target: string, kind: string, project: string, environment: string,
  listed: readonly string[], planned: readonly { ref: string; kind: string; action: string }[], inventory: Inventory,
): string[] {
  const seen: Observed | null = inventory.observe(target);
  if (seen === null) {
    const made = planned.some((item) => item.ref === target && item.kind === kind && item.action === "create");
    return made && listed.includes(target) ? [] : ["dependency_missing"];
  }
  if (seen.kind !== kind) return ["dependency_missing"];
  if (seen.project !== project) return ["dependency_foreign"];
  return seen.environment === environment ? [] : ["dependency_other_environment"];
}

/** Removal needs an unused resource, a retention clearance from somebody else and, where there is data, a tested restore. */
export const removalPreflight: Preflight = (change, plan, inventory, now, policy) => {
  if (change.action !== "retire") return [];
  const found: string[] = [];
  const seen = inventory.observe(change.ref);
  if ((seen?.dependents ?? []).length > 0) found.push("still_in_use");
  const cleared = change.retention;
  if (cleared === null) found.push("retention_not_cleared");
  else {
    if (cleared.target !== change.ref) found.push("retention_of_other_target");
    if (cleared.clearedBy === plan.actor) found.push("retention_self_cleared");
    if (cleared.holdUntil !== null && cleared.holdUntil > now) found.push("retention_hold");
    if (cleared.clearedAt > now || Date.parse(now) - Date.parse(cleared.clearedAt) > policy.maxProofAgeSeconds * 1000) found.push("retention_clearance_too_old");
  }
  // The objects of a Worker keep their data in the Worker, so it goes with it.
  const objects = change.kind === "worker" && ((seen?.state ?? null) as { lifecycleDigest?: unknown } | null)?.lifecycleDigest !== null;
  if (HOLDS_DATA.has(change.kind) || objects) {
    if (plan.recovery.dataRecoveryPlan === null) found.push("data_recovery_plan_missing");
    if (change.kind === "d1_database" && seen !== null && !historyKnown(seen.state)) found.push("migration_state_unknown");
    found.push(...restoreProblems(change.restore, change.ref, appliedNames(seen?.state ?? null).length, now, policy.maxProofAgeSeconds));
  }
  return found;
};

/** The state a change should leave behind. `ignore` names fields that the provider sets by itself. */
export function predict(change: { kind: string; action: string; desired: Json }, before: Json): { state: Json; ignore: readonly string[] } {
  const old = (before ?? {}) as JsonObject;
  const next = (change.desired ?? {}) as JsonObject;
  if (change.action === "retire") return { state: null, ignore: [] };
  if (change.kind === "d1_database") {
    if (change.action === "create") return { state: { ...next, applied: [] }, ignore: [] };
    if (change.action === "migrate") {
      const pending = (next["pending"] as readonly JsonObject[]).map((item) => item["name"]!);
      return { state: { ...old, applied: [...appliedNames(before), ...pending] }, ignore: [] };
    }
    return { state: { ...old, ...next }, ignore: [] };
  }
  // Each accepted change of a ruleset moves its version by one.
  if (change.kind === "ruleset") return { state: { ...next, version: Number(next["version"]) + 1 }, ignore: [] };
  // The provider makes a new Worker version for a settings change, so the active version cannot be known in advance.
  if (change.kind === "worker" && change.action === "configure") return { state: { ...old, ...next }, ignore: ["active"] };
  // A secret can be read back only as "present". Its value is never compared and never claimed.
  if (change.kind === "worker_secret") return { state: { worker: next["worker"]!, name: next["name"]!, present: true }, ignore: [] };
  return { state: next, ignore: [] };
}
