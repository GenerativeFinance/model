import { SignalError, closed } from "../metrics/basics.ts";
import type { CallBudget, Clock } from "../metrics/query.ts";
import type { Scope } from "../metrics/scope.ts";
import type { BudgetGuard } from "../cost/budget.ts";
import type { Money } from "../cost/money.ts";
import { CaseRegister, review, type Review } from "../incident/case.ts";
import { observe, type Ports, type ServiceSpec, type Snapshot } from "../incident/observe.ts";
import type { Alert } from "../incident/symptoms.ts";
import type { Autonomy } from "./autonomy.ts";

export interface MonitorParts {
  readonly scope: () => Scope;
  readonly specs: readonly ServiceSpec[];
  readonly ports: Ports;
  readonly clock: Clock;
  readonly autonomy: Autonomy;
  readonly budget: BudgetGuard;
  /** Highest cost of one round of reads. Null means unknown, which stops monitoring. */
  readonly roundCost: Money | null;
  readonly limits: { readonly calls: number; readonly bytes: number; readonly milliseconds: number };
  readonly regions: ReadonlySet<string>;
  readonly register: CaseRegister;
  readonly intervalMs: number;
  readonly blindRoundsBeforeHalt: number;
}

export type Round =
  | { readonly state: "skipped"; readonly reason: string }
  | { readonly state: "done"; readonly snapshot: Snapshot; readonly review: Review; readonly outcomes: readonly { readonly fingerprint: string; readonly outcome: string }[]; readonly blind: boolean };

/** Scheduled read-only monitoring. It reads and records, in every mode except `halted`. */
export class Monitor {
  readonly #parts: MonitorParts;
  #last: number | null = null;
  #blind = 0;
  #rounds = 0;
  #busy = false;

  constructor(parts: MonitorParts) {
    this.#parts = parts;
  }

  async round(alerts: readonly Alert[] = []): Promise<Round> {
    const { autonomy, clock, budget, limits, intervalMs } = this.#parts;
    const now = clock.now();
    const skip = (reason: string): Round => ({ state: "skipped", reason });
    if (this.#busy) return skip("round_in_progress");
    if ((await autonomy.current(now)) === "halted") return skip(`halted_${autonomy.haltedBy ?? "unknown"}`);
    if (this.#last !== null && now - this.#last < intervalMs) return skip("too_early");
    const id = `round-${this.#rounds + 1}-${now}`;
    const reserved = budget.reserve(id, this.#parts.roundCost, limits.calls, now);
    if (!reserved.granted) { autonomy.halt("cost", now); return skip(`budget_${reserved.reason}`); }
    this.#busy = true;
    this.#last = now;
    this.#rounds += 1;
    try {
      const allowed: CallBudget = { maxCalls: limits.calls, maxBytes: limits.bytes, deadline: now + limits.milliseconds };
      const snapshot = await observe(this.#parts.scope(), this.#parts.specs, this.#parts.ports, clock, allowed, this.#parts.regions);
      const found = review(snapshot, alerts);
      const outcomes = found.cases.map((file) => this.#parts.register.record(file));
      // Blind means that no service could be judged. It is trouble of the monitor, not good news.
      const blind = [...snapshot.services.values()].every((s) => s.verdict.state === "unknown");
      this.#blind = blind ? this.#blind + 1 : 0;
      if (this.#blind >= this.#parts.blindRoundsBeforeHalt) autonomy.halt("missing_signals", clock.now());
      return { state: "done", snapshot, review: found, outcomes, blind };
    } catch (error) {
      autonomy.halt(error instanceof SignalError && error.code === "denied" ? "scope_changed" : "internal", clock.now());
      return skip(error instanceof SignalError ? error.reason : "internal");
    } finally {
      budget.settle(id, null);
      this.#busy = false;
    }
  }
}

/** Mode from a `gefi.model.health-report.v1` document (model pull request 90). Anything unexpected stops work. */
export function controllerMode(document: unknown, now: number, freshnessMs: number): "ready" | "read_only" | "stopped" {
  try {
    const report = closed(document, ["contract", "at", "mode", "checks"]);
    const at = Date.parse(String(report["at"]));
    if (report["contract"] !== "gefi.model.health-report.v1" || !(at <= now && now - at <= freshnessMs)) return "stopped";
    return report["mode"] === "ready" || report["mode"] === "read_only" ? report["mode"] : "stopped";
  } catch {
    return "stopped";
  }
}

/** Share of shadow decisions that a reviewer agreed with. Undecided ones count against it. */
export function shadowAgreement(decisions: readonly { readonly wouldRun: boolean; readonly reviewer: boolean | null }[]): { readonly agreementBps: number; readonly falseActions: number; readonly undecided: number } {
  const undecided = decisions.filter((d) => d.reviewer === null).length;
  const agreed = decisions.filter((d) => d.reviewer === d.wouldRun).length;
  return {
    agreementBps: decisions.length === 0 ? 0 : Math.floor((agreed * 10_000) / decisions.length),
    falseActions: decisions.filter((d) => d.wouldRun && d.reviewer === false).length, undecided,
  };
}

