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
  | { readonly granted: false; readonly reason: "no_approval" | "expired" | "unknown_cost" | "limit_reached" | "calls_exhausted" | "shut_down" | "currency_mismatch" | "memory_unavailable" };

interface Entry {
  readonly day: number;
  readonly amount: Money;
  open: boolean;
}

/** Keeps the use of a budget beyond the end of a process. `update` reads, decides and writes in one step for all processes. */
export interface BudgetMemory {
  readBudget(): string | null;
  update<T>(work: (body: string | null) => { readonly body?: string; readonly result: T }): T;
}

interface Kept {
  readonly contract: "gefi.cloudflare.budget-memory.v1";
  readonly project: string;
  readonly approval: string | null;
  readonly stopped: string | null;
  readonly entries: readonly (readonly [id: string, day: number, pico: string, currency: Money["currency"], open: boolean])[];
  readonly calls: readonly (readonly [day: number, used: number])[];
}

/** Longer than any limit looks back. What was used on a day is needed again when a clock is set back. */
const KEEP_DAYS = 7;

/**
 * Daily spend and call limits for one project. A reservation counts in full until its real cost is known, so a failed or
 * retried call is paid for as well. With a memory, several processes share one budget and a restart does not refill it.
 */
export class BudgetGuard {
  readonly #policy: BudgetPolicy;
  readonly #memory: BudgetMemory | null;
  #entries = new Map<string, Entry>();
  #calls = new Map<number, number>();
  #stopped: string | null = null;

  constructor(policy: BudgetPolicy, memory: BudgetMemory | null = null) {
    if (policy.limit.pico < 0n) throw new SignalError("invalid", "budget_malformed");
    count(policy.maxCalls);
    this.#policy = policy;
    this.#memory = memory;
  }

  /** One step: what every process used so far, the change, and the result on the disk. */
  #shared<T>(work: () => T, changed: (result: T) => boolean = () => true): T {
    if (!this.#memory) return work();
    return this.#memory.update((body) => {
      this.#read(body);
      const result = work();
      return changed(result) ? { body: this.#text(), result } : { result };
    });
  }

  #inspect<T>(work: () => T): T {
    if (this.#memory) this.#read(this.#memory.readBudget());
    return work();
  }

  #read(body: string | null): void {
    this.#entries = new Map(); this.#calls = new Map(); this.#stopped = null;
    if (body === null) return;
    const kept = JSON.parse(body) as Kept;
    if (kept.contract !== "gefi.cloudflare.budget-memory.v1" || kept.project !== this.#policy.project) throw new SignalError("internal", "memory_damaged");
    for (const [id, day, pico, currency, open] of kept.entries) this.#entries.set(id, { day, amount: { pico: BigInt(pico), currency }, open });
    for (const [day, used] of kept.calls) this.#calls.set(day, used);
    // Only a new approval ends a stop. What was spent today stays spent.
    this.#stopped = kept.approval === this.#policy.approval ? kept.stopped : null;
  }

  #text(): string {
    const last = Math.max(0, ...this.#calls.keys());
    const entries = [...this.#entries].filter(([, e]) => last - e.day <= KEEP_DAYS).map(([id, e]) => [id, e.day, String(e.amount.pico), e.amount.currency, e.open] as const);
    const kept: Kept = { contract: "gefi.cloudflare.budget-memory.v1", project: this.#policy.project, approval: this.#policy.approval, stopped: this.#stopped, entries, calls: [...this.#calls].filter(([day]) => last - day <= KEEP_DAYS) };
    return JSON.stringify(kept);
  }

  get stopped(): string | null {
    return this.#inspect(() => this.#stopped);
  }

  spent(now: number): Money {
    return this.#inspect(() => this.#spent(now));
  }

  #spent(now: number): Money {
    const day = Math.floor(now / DAY);
    return [...this.#entries.values()].filter((e) => e.day === day).reduce((sum, e) => plus(sum, e.amount), zero(this.#policy.limit.currency));
  }

  /** `cost` is the highest amount the action can cause, or null when nobody knows. Unknown is refused. */
  reserve(id: string, cost: Money | null, calls: number, now: number): Reservation {
    return this.#admit(id, cost, calls, now, true);
  }

  /** Use the current shared limits to assess a shadow decision without recording a spend or a call. */
  preview(id: string, cost: Money | null, calls: number, now: number): Reservation {
    return this.#admit(id, cost, calls, now, false);
  }

  #admit(id: string, cost: Money | null, calls: number, now: number, reserve: boolean): Reservation {
    try {
      return reserve ? this.#shared(() => this.#check(id, cost, calls, now, true), (result) => result.granted)
        : this.#inspect(() => this.#check(id, cost, calls, now, false));
    } catch (error) {
      // Use that cannot be read is not zero.
      if (!this.#memory || (error instanceof SignalError && error.code === "conflict")) throw error;
      return { granted: false, reason: "memory_unavailable" };
    }
  }

  #check(id: string, cost: Money | null, calls: number, now: number, reserve: boolean): Reservation {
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
    if (compare(plus(this.#spent(now), cost), this.#policy.limit) > 0) return refuse("limit_reached");
    if (reserve) {
      this.#entries.set(id, { day, amount: cost, open: true });
      this.#calls.set(day, used + calls);
    }
    return { granted: true, id };
  }

  /** Records the real cost. Null keeps the full reservation. Going over what was reserved stops everything. */
  settle(id: string, actual: Money | null): void {
    this.#shared(() => this.#settle(id, actual));
  }

  #settle(id: string, actual: Money | null): void {
    const entry = this.#entries.get(id);
    if (!entry?.open) throw new SignalError("conflict", "reservation_not_open");
    entry.open = false;
    if (actual === null) return;
    if (compare(actual, entry.amount) > 0) this.#stopped ??= "cost_above_reservation";
    this.#entries.set(id, { ...entry, amount: actual });
  }

  /** There is no way back in code. An operator starts a new guard under a new approval. */
  shutDown(reason: string): void {
    this.#shared(() => { this.#stopped ??= reason; });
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
