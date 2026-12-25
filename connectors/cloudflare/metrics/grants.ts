/**
 * Which resource may be watched, and through which signals. Every resource is listed with its own signals. Nothing is
 * granted for a whole project, and nothing is granted by default.
 *
 * The policy of session B decides whether a call may run. This is a second check in the handlers, and the proposal for
 * the table that the policy needs: `monitoringNeed` names the signal and takes the operations from session A's register.
 */
import type { Kind, ToolCall } from "../contracts/v1/tools.ts";
import { tupleOf } from "../registry/tuples.ts";
import { SignalError } from "./basics.ts";

export const SIGNALS = ["analytics", "queue", "database", "deployments", "security", "audit"] as const;
export type Signal = (typeof SIGNALS)[number];

export interface MonitoringNeed {
  readonly signals: readonly Signal[];
  readonly operations: readonly string[];
  readonly privilege: "R" | "S";
}

const SIGNAL_OF: Readonly<Record<string, Signal>> = {
  "graphql.workers.invocations": "analytics", "graphql.d1.analytics": "database", "queues.metrics.get": "queue", "graphql.zones.firewall_events": "security",
  "accounts.audit.list": "audit", "workers.deployments.list": "deployments", "pages.deployments.list": "deployments",
};

/** What one monitoring call needs on one resource. Null means that the combination does not exist, so nobody can grant it. */
export function monitoringNeed(call: ToolCall, kind: Kind): MonitoringNeed | null {
  if (call.tool !== "cf_metrics" && call.tool !== "cf_health" && call.tool !== "cf_events") return null;
  const tuple = tupleOf(call, call.tool === "cf_metrics" ? call.input.refs.map(() => kind) : [kind]);
  if (!tuple || (tuple.privilege !== "R" && tuple.privilege !== "S")) return null;
  // Logs and traces have no approved source, so there is no signal to grant for them.
  const signals = tuple.operations.map((id) => SIGNAL_OF[id]);
  if (signals.length === 0 || signals.includes(undefined)) return null;
  return { signals: [...new Set(signals as Signal[])], operations: tuple.operations, privilege: tuple.privilege };
}

export interface MonitoringGrant {
  readonly project: string;
  readonly env: string;
  readonly ref: string;
  readonly signals: readonly Signal[];
  /** Reference of the owner's decision. */
  readonly decision: string;
  readonly expiresAt: number;
}

export type GrantAnswer = "granted" | "not_granted" | "expired" | "withdrawn";

/** A resource without an entry and a resource that does not exist give the same answer. */
export class MonitoringGrants {
  readonly #grants = new Map<string, MonitoringGrant>();
  readonly #withdrawn = new Set<string>();

  constructor(grants: readonly MonitoringGrant[]) {
    for (const grant of grants) {
      const key = JSON.stringify([grant.project, grant.env, grant.ref]);
      if (this.#grants.has(key)) throw new SignalError("invalid", "grant_repeated");
      if (!grant.decision || !Number.isSafeInteger(grant.expiresAt) || grant.signals.length === 0 || !grant.signals.every((s) => SIGNALS.includes(s))) throw new SignalError("invalid", "grant_malformed");
      this.#grants.set(key, grant);
    }
  }

  /** Holds from the next read on. There is no way back. A new decision needs a new object. */
  withdraw(decision: string): void {
    this.#withdrawn.add(decision);
  }

  ask(project: string, env: string, ref: string, signal: Signal, now: number): GrantAnswer {
    const grant = this.#grants.get(JSON.stringify([project, env, ref]));
    if (!grant?.signals.includes(signal)) return "not_granted";
    if (this.#withdrawn.has(grant.decision)) return "withdrawn";
    return now < grant.expiresAt ? "granted" : "expired";
  }
}
