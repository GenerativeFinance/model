import { DAY, SignalError, digest } from "../metrics/basics.ts";
import type { Clock } from "../metrics/query.ts";
import type { BudgetGuard } from "../cost/budget.ts";
import type { Money } from "../cost/money.ts";
import type { CaseRegister } from "../incident/case.ts";
import { EVALUATION } from "../incident/observe.ts";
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
  readonly incident?: IncidentReference;
}

export interface IncidentReference {
  readonly fingerprint: string;
  readonly evidence: string;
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

/** Times are UTC milliseconds. A null target covers the whole authorized scope. */
export interface MaintenanceWindow {
  readonly scope: string;
  readonly target: string | null;
  readonly from: number;
  readonly until: number;
}

export interface ActionReview {
  readonly scope: string;
  readonly revision: number;
  readonly preconditionsCheckedAt: number | null;
  readonly requiredPreconditions: readonly string[];
  readonly budgetCheckedAt: number | null;
  readonly maximumCalls: number;
  readonly verification: string;
  readonly compensation: string;
  readonly owner: string;
  readonly expiresAt: number;
  readonly incident: IncidentReference | null;
}

export interface Receipt {
  readonly id: string;
  /** Digest of the whole request, to tell a repeat from another request under the same name. */
  readonly request: string;
  readonly at: number;
  readonly runbook: string;
  readonly target: string;
  readonly mode: Mode;
  readonly decision: string | null;
  readonly result: "refused" | "proposed" | "would_run" | "started" | "succeeded" | "failed" | "unconfirmed";
  readonly reason: string;
  readonly fence: number | null;
  readonly calls: number;
  readonly escalate: boolean;
  /** Present on review-only decisions. Older durable receipts may omit it. */
  readonly review?: ActionReview;
  readonly digest: string;
}

export interface ReceiptPort {
  /** Whose receipts these are. An engine for another project or environment refuses the port. */
  readonly owner?: Owner;
  /**
   * Must be durable before it returns. Without a receipt there is no action. A second start of a request, and a start
   * under an older lease than one that already started, are refused with a `conflict`.
   */
  write(receipt: Receipt): Promise<void>;
  /**
   * All receipts of this request, those of this runbook at this target since a time, and every start of it without an end,
   * however old. The limits come from here, so they hold for a new process as well.
   */
  past(request: string, runbook: string, target: string, since: number): Promise<readonly Receipt[]>;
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
  /** Optional host calendar. A configured calendar that cannot be read holds actions. */
  readonly maintenance?: () => readonly MaintenanceWindow[];
  /** Incident-driven agents read the same scoped register as Patrol. */
  readonly cases?: Pick<CaseRegister, "get">;
  /** Mode of the controller from `gefi.model.health-report.v1` (model pull request 90). Only `ready` may start work. */
  readonly controller: () => "ready" | "read_only" | "stopped";
}

/** Tenants can use the same names for their targets, so a history belongs to one project and one environment. */
export interface Owner {
  readonly project: string;
  readonly env: string;
}

/** A refusal after the start is an end too: it says that nothing ran. */
export const ENDS: readonly Receipt["result"][] = ["succeeded", "failed", "unconfirmed", "refused"];

/**
 * Whether `end` ends this very start. It has to carry the same fence: another process that was refused the same request
 * writes a receipt under the same name, and that says nothing about the run that began.
 */
export const endsRun = (start: Receipt, end: Receipt): boolean => end.id === start.id && end.fence === start.fence && ENDS.includes(end.result);

export class Engine {
  readonly #parts: EngineParts;
  readonly #scope: string;
  readonly #seen = new Map<string, string>();

  constructor(parts: EngineParts) {
    if (parts.verifier.principal === parts.principal) throw new SignalError("invalid", "verifier_must_be_independent");
    const mine = parts.scope(), { owner } = parts.receipts;
    if (owner && (owner.project !== mine.project || owner.env !== mine.env)) throw new SignalError("denied", "receipts_of_other_scope");
    this.#parts = parts;
    this.#scope = scopeDigest(mine);
  }

  stop(cause: HaltCause = "operator"): void {
    this.#parts.autonomy.halt(cause, this.#parts.clock.now());
  }

  async #receipt(request: ActionRequest, mode: Mode, result: Receipt["result"], reason: string, fence: number | null = null, calls = 0, review?: ActionReview): Promise<Receipt> {
    const { clock, receipts, autonomy } = this.#parts;
    const escalate = result === "failed" || result === "unconfirmed" || reason === "maintenance_unavailable" ||
      (mode === "shadow" && reason.startsWith("budget_")) || autonomy.mode === "halted";
    const body = { id: request.id, request: digest(request), at: clock.now(), runbook: request.runbook, target: request.target, mode, decision: autonomy.decision, result, reason, fence, calls, escalate, ...(review === undefined ? {} : { review }) };
    const receipt = { ...body, digest: digest(body) };
    try { await receipts.write(receipt); } catch (error) {
      // Another process has this request, or a newer lease. Nothing is broken and nothing ran here.
      if (error instanceof SignalError && error.code === "conflict") throw error;
      this.stop("ledger");
      throw new SignalError("unavailable", "receipt_not_written");
    }
    return receipt;
  }

  #maintenance(target: string, at: number): "maintenance_window" | "maintenance_unavailable" | null {
    try {
      if (!this.#parts.maintenance) return null;
      const windows = this.#parts.maintenance();
      if (!Array.isArray(windows)) return "maintenance_unavailable";
      const scoped = windows.filter((w) => w.scope === this.#scope && (w.target === null || w.target === target));
      if (scoped.some((w) => !Number.isSafeInteger(w.from) || !Number.isSafeInteger(w.until) || w.from >= w.until)) return "maintenance_unavailable";
      return scoped.some((w) => w.from <= at && at < w.until) ? "maintenance_window" : null;
    } catch { return "maintenance_unavailable"; }
  }

  #review(request: ActionRequest, book: Runbook, preconditionsCheckedAt: number | null, budgetCheckedAt: number | null): ActionReview {
    return {
      scope: this.#scope, revision: book.revision, preconditionsCheckedAt, requiredPreconditions: [...book.preconditions], budgetCheckedAt,
      maximumCalls: book.mostCalls, verification: book.verification, compensation: book.compensation, owner: book.owner, expiresAt: request.expiresAt,
      incident: request.incident ? { fingerprint: request.incident.fingerprint, evidence: request.incident.evidence } : null,
    };
  }

  #incidentProblem(request: ActionRequest, at: number): "incident_evidence_required" | "incident_evidence_unavailable" | null {
    const { cases } = this.#parts;
    if (!request.incident) return cases ? "incident_evidence_required" : null;
    try {
      const { project, env } = this.#parts.scope();
      const entry = cases?.get(request.incident.fingerprint), file = entry?.file;
      if (entry?.state === "open" && entry.fingerprint === request.incident.fingerprint && file && file.project === project && file.env === env && file.refs.includes(request.target) &&
        file.disposition === "incident" && file.evidence === request.incident.evidence && file.at <= at &&
        at < request.expiresAt && request.expiresAt <= file.at + EVALUATION) return null;
    } catch { /* An unreadable case cannot support an action. */ }
    return "incident_evidence_unavailable";
  }

  /** Why the limits of the runbook forbid a run now. A run without an end counts as a run and needs a person. */
  #limit(past: readonly Receipt[], request: ActionRequest, book: Runbook, now: number, leased: boolean): string | null {
    const mine = past.filter((r) => r.runbook === book.id && r.target === request.target && now - r.at < DAY);
    const runs = mine.filter((r) => r.result === "started" || r.result === "would_run");
    const since = this.#parts.autonomy.decidedAt ?? -Infinity;
    // Only the holder of the lease can tell a crash from a run that is still going on.
    // A crash does not become harmless with time, so its age does not matter.
    const all = past.filter((r) => r.runbook === book.id && r.target === request.target);
    if (leased && all.some((r) => r.result === "started" && r.at >= since && !all.some((e) => endsRun(r, e)))) return "previous_run_unfinished";
    if (runs.some((r) => now - r.at < book.cooldownMs)) return "cooldown";
    return runs.length >= book.mostPerDay ? "daily_limit" : null;
  }

  /** Decides about one request. `shadow` goes through every check and stops before the effect. */
  async handle(request: ActionRequest): Promise<Receipt> {
    const { autonomy, clock, leases, budget, effects, controller } = this.#parts;
    const now = clock.now();
    const seen = this.#seen.get(request.id);
    if (seen !== undefined) throw new SignalError("conflict", seen === digest(request) ? "request_already_handled" : "request_id_reused");
    this.#seen.set(request.id, digest(request));
    const read = (): Promise<readonly Receipt[]> => this.#parts.receipts.past(request.id, request.runbook, request.target, clock.now() - DAY);
    let past: readonly Receipt[] | null;
    try { past = await read(); } catch { past = null; this.stop("ledger"); }
    const earlier = past?.find((r) => r.id === request.id);
    if (earlier) throw new SignalError("conflict", earlier.request === digest(request) ? "request_already_handled" : "request_id_reused");
    const mode = await autonomy.current(now);
    const refuse = (reason: string): Promise<Receipt> => this.#receipt(request, mode, "refused", reason);

    let book: Runbook;
    try { book = runbook(request.runbook); } catch (error) {
      if (error instanceof SignalError) return refuse(error.reason);
      throw error;
    }
    if (past === null) return refuse("receipts_unreadable");
    if (mode === "halted") return refuse(`halted_${autonomy.haltedBy ?? "unknown"}`);
    if (mode === "observe") return refuse("observe_only");
    const scope = this.#parts.scope();
    if (scope.revoked || scopeDigest(scope) !== this.#scope) { this.stop("scope_changed"); return refuse("scope_changed"); }
    if (request.scope !== this.#scope || !scope.targets.has(request.target)) return refuse("target_not_in_scope");
    if (request.revision !== book.revision) return refuse("runbook_revision_changed");
    if (now >= request.expiresAt) return refuse("request_expired");
    const scheduled = this.#maintenance(request.target, clock.now());
    if (scheduled !== null) return refuse(scheduled);
    const evidence = this.#incidentProblem(request, clock.now());
    if (evidence !== null) return refuse(evidence);
    if (mode === "propose") return this.#receipt(request, mode, "proposed", "waits_for_a_person", null, 0, this.#review(request, book, null, null));
    if (controller() !== "ready") return refuse("controller_not_ready");

    const key = `${scope.project}/${scope.env}/${book.id}/${request.target}`;
    const limit = this.#limit(past, request, book, now, false);
    if (limit) return refuse(limit);
    let met: ReadonlySet<string>;
    try { met = await effects.preconditions(book.id, request.target); } catch { this.stop("missing_signals"); return refuse("preconditions_unknown"); }
    const unmet = book.preconditions.find((p) => !met.has(p));
    if (unmet) return refuse(`precondition_${unmet}`);
    const preconditionsCheckedAt = clock.now();

    // The preconditions take time. The request has to be valid when it is acted on, not only when it came in.
    if (clock.now() >= request.expiresAt) return refuse("request_expired");
    let lease;
    try { lease = await acquire(leases, key, this.#parts.worker, clock.now(), book.leaseMs); } catch { return refuse("lease_store_unreachable"); }
    if (!lease) return refuse("lease_held");
    try {
      // Another worker may have run it between the first look and the lease.
      let fresh: readonly Receipt[];
      try { fresh = await read(); } catch { this.stop("ledger"); return await refuse("receipts_unreadable"); }
      if (fresh.some((r) => r.id === request.id)) throw new SignalError("conflict", "request_already_handled");
      const late = this.#limit(fresh, request, book, clock.now(), true);
      if (late === "previous_run_unfinished") this.stop("internal");
      if (late) return await refuse(late);
      const currentWindow = this.#maintenance(request.target, clock.now());
      if (currentWindow !== null) return await refuse(currentWindow);
      if (mode === "shadow") {
        if ((await autonomy.current(clock.now())) !== "shadow") return await refuse(`halted_${autonomy.haltedBy ?? "mode_changed"}`);
        if (!(await holds(leases, lease, clock.now()))) { this.stop("lease_lost"); return await refuse("lease_lost"); }
        if (this.#scopeChanged()) { this.stop("scope_changed"); return await refuse("scope_changed"); }
        if (controller() !== "ready") return await refuse("controller_not_ready");
        const checkedAt = clock.now();
        if (checkedAt >= request.expiresAt) return await refuse("request_expired");
        const maintenance = this.#maintenance(request.target, checkedAt);
        if (maintenance !== null) return await refuse(maintenance);
        const evidence = this.#incidentProblem(request, checkedAt);
        if (evidence !== null) return await refuse(evidence);
        const preview = budget.preview(request.id, this.#parts.callCost, book.mostCalls, checkedAt);
        if (!preview.granted) {
          if (preview.reason === "memory_unavailable") this.stop("ledger");
          return await refuse(`budget_${preview.reason}`);
        }
        return await this.#receipt(request, mode, "would_run", "shadow_has_no_effect", lease.fence, 0, this.#review(request, book, preconditionsCheckedAt, checkedAt));
      }
      const reserved = budget.reserve(request.id, this.#parts.callCost, book.mostCalls, clock.now());
      if (!reserved.granted) {
        if (reserved.reason === "memory_unavailable") this.stop("ledger");
        if (reserved.reason === "limit_reached" || reserved.reason === "calls_exhausted" || reserved.reason === "shut_down") this.stop("cost");
        return await refuse(`budget_${reserved.reason}`);
      }
      // Asked again as late as possible: the approval, the scope and the lease may have gone while the checks ran.
      const again = await autonomy.current(clock.now());
      const mine = await holds(leases, lease, clock.now());
      if (again !== "enabled") { this.#settle(request.id); return await refuse(`halted_${autonomy.haltedBy ?? "mode_changed"}`); }
      if (!mine) { this.#settle(request.id); this.stop("lease_lost"); return await refuse("lease_lost"); }
      if (this.#scopeChanged()) { this.#settle(request.id); this.stop("scope_changed"); return await refuse("scope_changed"); }
      // The intent is durable before the effect. After a crash in between, everyone can see that a run began. The checks of
      // time, lease and approval follow it, because writing takes time too.
      try { await this.#receipt(request, "enabled", "started", "about_to_run", lease.fence); } catch (error) { this.#settle(request.id); throw error; }
      const problem = clock.now() >= request.expiresAt ? "request_expired" : (await autonomy.current(clock.now())) !== "enabled" ? `halted_${autonomy.haltedBy ?? "mode_changed"}`
        : !(await holds(leases, lease, clock.now())) ? "lease_lost" : this.#scopeChanged() ? "scope_changed" : this.#maintenance(request.target, clock.now()) ?? this.#incidentProblem(request, clock.now());
      if (problem) {
        this.#settle(request.id);
        if (problem === "lease_lost" || problem === "scope_changed") this.stop(problem);
        // With the fence, so that this start has an end.
        return await this.#receipt(request, mode, "refused", problem, lease.fence);
      }
      return await this.#act(request, book, lease.fence, fresh);
    } finally {
      try { await release(leases, lease, clock.now()); } catch { /* It expires by itself. */ }
    }
  }

  #scopeChanged(): boolean {
    const now = this.#parts.scope();
    return now.revoked || scopeDigest(now) !== this.#scope;
  }

  /** The reservation stays in full if this cannot be stored. The receipt of the run matters more, so it still follows. */
  #settle(id: string): void {
    try { this.#parts.budget.settle(id, null); } catch { this.stop("ledger"); }
  }

  async #act(request: ActionRequest, book: Runbook, fence: number, past: readonly Receipt[]): Promise<Receipt> {
    const { effects, verifier } = this.#parts;
    let outcome: Outcome;
    try { outcome = await effects.run(book.id, request.target, fence); } catch { outcome = "unknown"; }
    this.#settle(request.id);
    let confirmed: boolean | null = null;
    if (outcome !== "failed") {
      try { confirmed = await verifier.confirm(book.id, request.target); } catch { /* Not confirmed. */ }
    }
    if (outcome === "succeeded" && confirmed === true) {
      return this.#receipt(request, "enabled", "succeeded", "independently_confirmed", fence, book.mostCalls);
    }
    if (outcome === "succeeded" && confirmed === false) this.stop("false_action");
    const ends = past.filter((r) => r.runbook === book.id && r.target === request.target && (r.result === "succeeded" || r.result === "failed" || r.result === "unconfirmed")).sort((a, b) => a.at - b.at);
    const failures = ends.length - 1 - ends.findLastIndex((r) => r.result === "succeeded") + 1;
    if (failures >= book.failuresBeforeHalt) this.stop("repeated_failure");
    return this.#receipt(request, "enabled", outcome === "failed" ? "failed" : "unconfirmed", outcome === "failed" ? "effect_failed" : confirmed === false ? "claim_contradicted" : "outcome_unknown", fence, book.mostCalls);
  }
}
