import { DAY, SignalError, digest } from "../metrics/basics.ts";
import type { Clock } from "../metrics/query.ts";
import type { BudgetGuard } from "../cost/budget.ts";
import type { Money } from "../cost/money.ts";
import { scopeDigest, type Autonomy, type HaltCause, type Mode } from "./autonomy.ts";
import { acquire, holds, release, type LeaseStore } from "./lease.ts";
import { runbook, type Runbook, type RunbookId } from "./runbooks.ts";
import type { Scope } from "../metrics/scope.ts";

/** Bound to one target, one case of trouble and one revision of the runbook. */
export interface ActionRequest {
  readonly id: string;
  readonly runbook: string;
  readonly revision: number;
  readonly target: string;
  readonly scope: string;
  readonly expiresAt: number;
  readonly requestedBy: "monitor" | "model";
}

export type Outcome = "succeeded" | "failed" | "unknown";

/** The two effects. An adapter for `retry_inventory_read` belongs to session C and must be read-only. */
export interface Effects {
  preconditions(id: RunbookId, target: string): Promise<ReadonlySet<string>>;
  run(id: RunbookId, target: string, fence: number): Promise<Outcome>;
}

/** Looks at the result with another identity than the one that acted. */
export interface Verifier {
  readonly principal: string;
  confirm(id: RunbookId, target: string): Promise<boolean | null>;
}

export interface Receipt {
  readonly id: string;
  readonly at: number;
  readonly runbook: string;
  readonly target: string;
  readonly mode: Mode;
  readonly decision: string | null;
  readonly result: "refused" | "proposed" | "would_run" | "succeeded" | "failed" | "unconfirmed";
  readonly reason: string;
  readonly fence: number | null;
  readonly calls: number;
  readonly escalate: boolean;
  readonly digest: string;
}

export interface ReceiptPort {
  /** Must be durable before it returns. Without a receipt there is no action. */
  write(receipt: Receipt): Promise<void>;
}

export interface EngineParts {
  readonly scope: () => Scope;
  readonly principal: string;
  readonly worker: string;
  readonly autonomy: Autonomy;
  readonly leases: LeaseStore;
  readonly budget: BudgetGuard;
  readonly callCost: Money | null;
  readonly effects: Effects;
  readonly verifier: Verifier;
  readonly receipts: ReceiptPort;
  readonly clock: Clock;
  /** Mode of the controller from `gefi.model.health-report.v1` (model pull request 90). Only `ready` may start work. */
  readonly controller: () => "ready" | "read_only" | "stopped";
}

export class Engine {
  readonly #parts: EngineParts;
  readonly #scope: string;
  readonly #seen = new Map<string, string>();
  readonly #runs = new Map<string, number[]>();
  readonly #failures = new Map<string, number>();

  constructor(parts: EngineParts) {
    if (parts.verifier.principal === parts.principal) throw new SignalError("invalid", "verifier_must_be_independent");
    this.#parts = parts;
    this.#scope = scopeDigest(parts.scope());
  }

  stop(cause: HaltCause = "operator"): void {
    this.#parts.autonomy.halt(cause, this.#parts.clock.now());
  }

  async #receipt(request: ActionRequest, mode: Mode, result: Receipt["result"], reason: string, fence: number | null = null, calls = 0): Promise<Receipt> {
    const { clock, receipts, autonomy } = this.#parts;
    const escalate = result === "failed" || result === "unconfirmed" || autonomy.mode === "halted";
    const body = { id: request.id, at: clock.now(), runbook: request.runbook, target: request.target, mode, decision: autonomy.decision, result, reason, fence, calls, escalate };
    const receipt = { ...body, digest: digest(body) };
    try { await receipts.write(receipt); } catch {
      this.stop("ledger");
      throw new SignalError("unavailable", "receipt_not_written");
    }
    return receipt;
  }

  /** Decides about one request. `shadow` goes through every check and stops before the effect. */
  async handle(request: ActionRequest): Promise<Receipt> {
    const { autonomy, clock, leases, budget, effects, controller } = this.#parts;
    const now = clock.now();
    const seen = this.#seen.get(request.id);
    if (seen !== undefined) throw new SignalError("conflict", seen === digest(request) ? "request_already_handled" : "request_id_reused");
    this.#seen.set(request.id, digest(request));
    const mode = await autonomy.current(now);
    const refuse = (reason: string): Promise<Receipt> => this.#receipt(request, mode, "refused", reason);

    let book: Runbook;
    try { book = runbook(request.runbook); } catch (error) {
      if (error instanceof SignalError) return refuse(error.reason);
      throw error;
    }
    if (mode === "halted") return refuse(`halted_${autonomy.haltedBy ?? "unknown"}`);
    if (mode === "observe") return refuse("observe_only");
    const scope = this.#parts.scope();
    if (scope.revoked || scopeDigest(scope) !== this.#scope) { this.stop("scope_changed"); return refuse("scope_changed"); }
    if (request.scope !== this.#scope || !scope.targets.has(request.target)) return refuse("target_not_in_scope");
    if (request.revision !== book.revision) return refuse("runbook_revision_changed");
    if (now >= request.expiresAt) return refuse("request_expired");
    if (mode === "propose") return this.#receipt(request, mode, "proposed", "waits_for_a_person");
    if (controller() !== "ready") return refuse("controller_not_ready");

    const key = `${scope.project}/${book.id}/${request.target}`;
    const recent = (this.#runs.get(key) ?? []).filter((at) => now - at < DAY);
    if (recent.some((at) => now - at < book.cooldownMs)) return refuse("cooldown");
    if (recent.length >= book.mostPerDay) return refuse("daily_limit");
    let met: ReadonlySet<string>;
    try { met = await effects.preconditions(book.id, request.target); } catch { this.stop("missing_signals"); return refuse("preconditions_unknown"); }
    const unmet = book.preconditions.find((p) => !met.has(p));
    if (unmet) return refuse(`precondition_${unmet}`);

    if (mode === "shadow") {
      this.#runs.set(key, [...recent, now]);
      return this.#receipt(request, mode, "would_run", "shadow_has_no_effect");
    }

    let lease;
    try { lease = await acquire(leases, key, this.#parts.worker, now, book.leaseMs); } catch { return refuse("lease_store_unreachable"); }
    if (!lease) return refuse("lease_held");
    try {
      const reserved = budget.reserve(request.id, this.#parts.callCost, book.mostCalls, clock.now());
      if (!reserved.granted) {
        if (reserved.reason === "limit_reached" || reserved.reason === "calls_exhausted" || reserved.reason === "shut_down") this.stop("cost");
        return await refuse(`budget_${reserved.reason}`);
      }
      // Asked again as late as possible: the approval, the scope and the lease may have gone while the checks ran.
      const again = await autonomy.current(clock.now());
      const mine = await holds(leases, lease, clock.now());
      if (again !== "enabled") { budget.settle(request.id, null); return await refuse(`halted_${autonomy.haltedBy ?? "mode_changed"}`); }
      if (!mine) { budget.settle(request.id, null); this.stop("lease_lost"); return await refuse("lease_lost"); }
      if (scopeDigest(this.#parts.scope()) !== this.#scope || this.#parts.scope().revoked) { budget.settle(request.id, null); this.stop("scope_changed"); return await refuse("scope_changed"); }
      this.#runs.set(key, [...recent, clock.now()]);
      return await this.#act(request, book, lease.fence, key);
    } finally {
      try { await release(leases, lease, clock.now()); } catch { /* It expires by itself. */ }
    }
  }

  async #act(request: ActionRequest, book: Runbook, fence: number, key: string): Promise<Receipt> {
    const { effects, verifier, budget } = this.#parts;
    let outcome: Outcome;
    try { outcome = await effects.run(book.id, request.target, fence); } catch { outcome = "unknown"; }
    budget.settle(request.id, null);
    let confirmed: boolean | null = null;
    if (outcome !== "failed") {
      try { confirmed = await verifier.confirm(book.id, request.target); } catch { /* Not confirmed. */ }
    }
    if (outcome === "succeeded" && confirmed === true) {
      this.#failures.set(key, 0);
      return this.#receipt(request, "enabled", "succeeded", "independently_confirmed", fence, book.mostCalls);
    }
    if (outcome === "succeeded" && confirmed === false) this.stop("false_action");
    const failures = (this.#failures.get(key) ?? 0) + 1;
    this.#failures.set(key, failures);
    if (failures >= book.failuresBeforeHalt) this.stop("repeated_failure");
    return this.#receipt(request, "enabled", outcome === "failed" ? "failed" : "unconfirmed", outcome === "failed" ? "effect_failed" : confirmed === false ? "claim_contradicted" : "outcome_unknown", fence, book.mostCalls);
  }
}
