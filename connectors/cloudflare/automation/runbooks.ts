import { HOUR, MINUTE, SignalError, digest } from "../metrics/basics.ts";
import { PROHIBITED } from "./autonomy.ts";

export type RunbookId = "group_alerts" | "retry_inventory_read";

export interface Runbook {
  readonly id: RunbookId;
  readonly revision: number;
  readonly purpose: string;
  readonly effect: "local_record" | "provider_read";
  readonly preconditions: readonly string[];
  readonly cooldownMs: number;
  readonly mostPerDay: number;
  /** Highest number of provider reads in one run. */
  readonly mostCalls: number;
  readonly leaseMs: number;
  readonly failuresBeforeHalt: number;
  readonly verification: string;
  readonly compensation: string;
  readonly owner: string;
}

/** Everything that automation may ever do. Both are reversible, and neither can change a cloud resource. */
export const RUNBOOKS: Readonly<Record<RunbookId, Runbook>> = Object.freeze({
  group_alerts: Object.freeze({
    id: "group_alerts", revision: 1, purpose: "Join repeated alerts to one case", effect: "local_record",
    preconditions: ["alerts_present", "scope_unchanged"], cooldownMs: 5 * MINUTE, mostPerDay: 288, mostCalls: 0, leaseMs: MINUTE, failuresBeforeHalt: 3,
    verification: "every_alert_is_in_one_case", compensation: "ungroup_from_recorded_alert_ids", owner: "operations",
  }),
  retry_inventory_read: Object.freeze({
    id: "retry_inventory_read", revision: 1, purpose: "Repeat one failed read-only inventory job", effect: "provider_read",
    preconditions: ["job_failed_with_transient_error", "job_is_read_only", "not_retried_before", "scope_unchanged"],
    cooldownMs: HOUR, mostPerDay: 4, mostCalls: 1, leaseMs: 2 * MINUTE, failuresBeforeHalt: 2,
    verification: "second_reader_confirms_inventory_digest", compensation: "discard_result_and_keep_previous_inventory", owner: "operations",
  }),
});

export const RUNBOOK_DIGEST = digest(RUNBOOKS);

export function runbook(id: string): Runbook {
  if ((PROHIBITED as readonly string[]).includes(id)) throw new SignalError("denied", "action_prohibited");
  if (!Object.hasOwn(RUNBOOKS, id)) throw new SignalError("denied", "action_not_listed");
  return RUNBOOKS[id as RunbookId];
}
