import { DAY, SignalError, closed, count, instant } from "../metrics/basics.ts";
import { compare, fromMicro, plus, text, toMicro, zero, type Money } from "./money.ts";

export interface BudgetPolicy {
  readonly project: string;
  readonly limit: Money;
  readonly maxCalls: number;
  /** Digest of the owner's approval. Without one nothing may be spent. */
  readonly approval: string | null;
  readonly expiresAt: number;
}

export type Reservation =
  | { readonly granted: true; readonly id: string }
  | { readonly granted: false; readonly reason: "no_approval" | "expired" | "unknown_cost" | "limit_reached" | "calls_exhausted" | "shut_down" | "currency_mismatch" };

interface Entry {
  readonly day: number;
  readonly amount: Money;
  open: boolean;
}

/**
 * Daily spend and call limits for one project. A reservation counts in full until its real cost is known, so a failed or
 * retried call is paid for as well. One process owns a guard. Sharing it needs the durable journal of issue 64.
 */
export class BudgetGuard {
  readonly #policy: BudgetPolicy;
  readonly #entries = new Map<string, Entry>();
  #calls = new Map<number, number>();
  #stopped: string | null = null;

  constructor(policy: BudgetPolicy) {
    if (policy.limit.pico < 0n) throw new SignalError("invalid", "budget_malformed");
    count(policy.maxCalls);
    this.#policy = policy;
  }

  get stopped(): string | null {
    return this.#stopped;
  }

  spent(now: number): Money {
    const day = Math.floor(now / DAY);
    return [...this.#entries.values()].filter((e) => e.day === day).reduce((sum, e) => plus(sum, e.amount), zero(this.#policy.limit.currency));
  }

  /** `cost` is the highest amount the action can cause, or null when nobody knows. Unknown is refused. */
  reserve(id: string, cost: Money | null, calls: number, now: number): Reservation {
    const refuse = (reason: Extract<Reservation, { granted: false }>["reason"]): Reservation => ({ granted: false, reason });
    if (this.#stopped) return refuse("shut_down");
    if (this.#entries.has(id)) throw new SignalError("conflict", "reservation_id_reused");
    if (this.#policy.approval === null) return refuse("no_approval");
    if (now >= this.#policy.expiresAt) return refuse("expired");
    if (cost === null || cost.pico < 0n) return refuse("unknown_cost");
    if (cost.currency !== this.#policy.limit.currency) return refuse("currency_mismatch");
    const day = Math.floor(now / DAY);
    const used = this.#calls.get(day) ?? 0;
    if (used + count(calls) > this.#policy.maxCalls) return refuse("calls_exhausted");
    if (compare(plus(this.spent(now), cost), this.#policy.limit) > 0) return refuse("limit_reached");
    this.#entries.set(id, { day, amount: cost, open: true });
    this.#calls.set(day, used + calls);
    return { granted: true, id };
  }

  /** Records the real cost. Null keeps the full reservation. Going over what was reserved stops everything. */
  settle(id: string, actual: Money | null): void {
    const entry = this.#entries.get(id);
    if (!entry?.open) throw new SignalError("conflict", "reservation_not_open");
    entry.open = false;
    if (actual === null) return;
    if (compare(actual, entry.amount) > 0) this.shutDown("cost_above_reservation");
    this.#entries.set(id, { ...entry, amount: actual });
  }

  /** There is no way back in code. An operator starts a new guard under a new approval. */
  shutDown(reason: string): void {
    this.#stopped ??= reason;
  }
}

/** Reads `gefi.model.ops-limits.v1` (model pull request 90), whose amounts are in millionths of a US dollar. */
export function budgetFromOpsLimits(document: unknown, project: string, maxCalls: number): BudgetPolicy {
  const found = closed(document, [
    "contract", "limits_id", "max_attempts", "machine_ms_per_day", "hosted_microusd_per_day", "hosted_approval", "stale_after_seconds",
    "retention_days", "max_state_bytes", "issued_at", "expires_at",
  ]);
  if (found["contract"] !== "gefi.model.ops-limits.v1") throw new SignalError("invalid", "contract_unknown");
  const approval = found["hosted_approval"];
  if (approval !== null && typeof approval !== "string") throw new SignalError("invalid", "ops_limits_malformed");
  const limit = fromMicro(count(found["hosted_microusd_per_day"]), "USD");
  if (approval === null && limit.pico !== 0n) throw new SignalError("invalid", "ops_limits_malformed");
  return { project, limit, maxCalls, approval, expiresAt: instant(found["expires_at"]) };
}

/** The `usage` part of an `attempt_finished` event in the ledger of pull request 90. A cost that is not known stays null. */
export function opsUsage(cost: Money | null, machineMs: number | null): Record<string, number | null> {
  if (cost && cost.currency !== "USD") throw new SignalError("invalid", "currency_mismatch");
  return { queue_ms: null, inference_ms: null, test_ms: null, machine_ms: machineMs, energy_mj: null, hosted_microusd: cost && toMicro(cost) };
}

export function show(value: Money): string {
  return `${text(value)} ${value.currency}`;
}
