import { SignalError, digest } from "../metrics/basics.ts";

export type Mode = "observe" | "propose" | "shadow" | "enabled" | "halted";
export type HaltCause =
  | "operator" | "missing_signals" | "scope_changed" | "cost" | "repeated_failure" | "lease_lost" | "approval_revoked" | "false_action" | "ledger" | "internal";

/** Never automated, whoever asks. The list is here to be refused by name. No code path implements any of them. */
export const PROHIBITED = Object.freeze([
  "production_rollout", "rollback", "dns_change", "policy_change", "secret_change", "migration", "deletion", "account_security", "approve",
  "merge", "close_case", "submit_issue", "configuration_change", "resume",
] as const);

/** An operator's decision. The verifier of session B checks the signature behind `reference`. */
export interface OperatorDecision {
  readonly reference: string;
  readonly operator: string;
  readonly to: Mode;
  readonly runbooks: string;
  readonly scope: string;
  readonly issuedAt: number;
  readonly expiresAt: number;
}

export interface DecisionPort {
  /** True only for a signed, unused, unrevoked decision by a person who operates this project. It uses the decision up. */
  consume(decision: OperatorDecision): Promise<boolean>;
  /** Asked before every effect, so that a withdrawal during a run counts. */
  stands(reference: string): Promise<boolean>;
}

/** Keeps a halt beyond the end of the process. Both calls are done when they return. */
export interface HaltMemory {
  halted(): Halt | null;
  /** The first halt stays until null removes it. */
  remember(halt: Halt | null): void;
}

export interface Halt {
  readonly cause: HaltCause;
  /** Null when nobody knows when it began, for example because a memory was found damaged. */
  readonly at: number | null;
}

/** What the phase gate needs before `enabled`. Simulated evidence can never open it. */
export interface PhaseEvidence {
  readonly simulated: boolean;
  readonly windows: readonly { readonly id: string; readonly cases: number; readonly verifiedBps: number; readonly outOfScope: number; readonly falseActions: number }[];
  readonly haltRecoveryBps: number;
  readonly independentReview: string | null;
}

export function gateProblems(evidence: PhaseEvidence | null): string[] {
  if (!evidence) return ["no_evidence"];
  const problems: string[] = [];
  const numbers = [evidence.haltRecoveryBps, ...evidence.windows.flatMap((w) => [w.cases, w.verifiedBps, w.outOfScope, w.falseActions])];
  // A value that is not a number passes every comparison below.
  if (!numbers.every((n) => Number.isSafeInteger(n) && n >= 0) || [evidence.haltRecoveryBps, ...evidence.windows.map((w) => w.verifiedBps)].some((n) => n > 10_000)) problems.push("evidence_malformed");
  if (evidence.simulated) problems.push("evidence_is_simulated");
  if (new Set(evidence.windows.map((w) => w.id)).size < 2) problems.push("two_independent_windows_required");
  if (evidence.windows.some((w) => w.cases < 50)) problems.push("window_below_50_cases");
  if (evidence.windows.some((w) => w.verifiedBps < 9_500)) problems.push("verified_resolution_below_95_percent");
  if (evidence.windows.some((w) => w.outOfScope > 0)) problems.push("out_of_scope_action");
  if (evidence.windows.some((w) => w.falseActions > 0)) problems.push("false_action");
  if (evidence.haltRecoveryBps < 10_000) problems.push("halt_and_recovery_not_fully_tested");
  if (evidence.independentReview === null) problems.push("independent_review_missing");
  return problems;
}

const NEXT: Readonly<Record<Mode, readonly Mode[]>> = {
  observe: ["propose", "halted"], propose: ["observe", "shadow", "halted"], shadow: ["observe", "propose", "enabled", "halted"],
  enabled: ["observe", "propose", "shadow", "halted"], halted: ["observe"],
};

/**
 * Who may do what, right now. It starts in `observe`. Anything can halt it, and only a fresh decision of an operator ends
 * a halt, back to `observe`. Moving up is one step at a time. With a memory, a restart does not end a halt, and a memory
 * that cannot be read is a reason to halt.
 */
export class Autonomy {
  #mode: Mode = "observe";
  #halt: Halt | null = null;
  #kept = true;
  #decision: OperatorDecision | null = null;
  readonly #runbooks: string;
  readonly #scope: string;
  readonly #decisions: DecisionPort;
  readonly #memory: HaltMemory | null;

  constructor(runbooks: string, scope: string, decisions: DecisionPort, memory: HaltMemory | null = null) {
    this.#runbooks = runbooks;
    this.#scope = scope;
    this.#decisions = decisions;
    this.#memory = memory;
    try { this.#halt = memory?.halted() ?? null; } catch { this.#halt = { cause: "ledger", at: null }; this.#kept = false; }
    if (this.#halt) this.#mode = "halted";
  }

  get mode(): Mode { return this.#mode; }
  get haltedBy(): HaltCause | null { return this.#halt?.cause ?? null; }
  /** When the standing decision was made. Null while none stands. */
  get decidedAt(): number | null { return this.#decision?.issuedAt ?? null; }
  get decision(): string | null { return this.#decision?.reference ?? null; }

  /** False while a halt is only in this process, so that a restart could lose it. */
  get haltKept(): boolean { return this.#kept; }

  #keep(): void {
    try { this.#memory?.remember(this.#halt); this.#kept = true; } catch { this.#kept = false; }
  }

  /** A halt without a time counts from the first moment at which somebody looks, so only a decision after that ends it. */
  #look(now: number): void {
    // Another process that shares the memory may have halted since. Its halt counts here as well.
    if (!this.#halt && this.#memory) {
      try { this.#halt = this.#memory.halted(); } catch { this.#halt = { cause: "ledger", at: null }; this.#kept = false; }
      if (this.#halt) { this.#mode = "halted"; this.#decision = null; }
    }
    if (this.#halt?.at === null) { this.#halt = { ...this.#halt, at: now }; this.#keep(); } else if (this.#halt && !this.#kept) this.#keep();
  }

  halt(cause: HaltCause, at: number | null): void {
    // The first cause is kept. It says what went wrong before everything that followed.
    this.#halt ??= { cause, at };
    this.#mode = "halted";
    this.#decision = null;
    this.#keep();
  }

  async change(decision: OperatorDecision, now: number, evidence: PhaseEvidence | null = null): Promise<void> {
    this.#look(now);
    const from = this.#mode, halted = this.#halt;
    if (decision.to === "halted") { this.halt("operator", now); return; }
    if (!NEXT[from].includes(decision.to)) throw new SignalError("denied", "transition_not_allowed");
    if (decision.runbooks !== this.#runbooks || decision.scope !== this.#scope) throw new SignalError("denied", "decision_for_other_scope");
    if (now < decision.issuedAt || now >= decision.expiresAt) throw new SignalError("denied", "decision_expired");
    if (halted && (halted.at === null || decision.issuedAt <= halted.at)) throw new SignalError("denied", "decision_older_than_halt");
    if (decision.to === "enabled") {
      const [problem] = gateProblems(evidence);
      if (problem) throw new SignalError("denied", problem);
    }
    if (!(await this.#decisions.consume(decision))) throw new SignalError("denied", "decision_not_verified");
    this.#look(now);
    // Something may have halted it while the decision was checked. That halt is newer, so it stands.
    if (this.#halt !== halted || this.#mode !== from) throw new SignalError("conflict", "mode_changed");
    if (halted) {
      try { this.#memory?.remember(null); } catch { throw new SignalError("unavailable", "halt_not_cleared"); }
    }
    this.#halt = null;
    this.#kept = true;
    this.#mode = decision.to;
    this.#decision = decision;
  }

  /** Falls back to `observe` when the decision has run out, and halts when it was withdrawn. */
  async current(now: number): Promise<Mode> {
    this.#look(now);
    const decision = this.#decision;
    if (this.#mode === "halted" || this.#mode === "observe" || !decision) return this.#mode;
    if (now >= decision.expiresAt) { this.#mode = "observe"; this.#decision = null; return this.#mode; }
    let stands = false;
    try { stands = await this.#decisions.stands(decision.reference); } catch { /* No answer is not a yes. */ }
    if (!stands) this.halt("approval_revoked", now);
    return this.#mode;
  }
}

export function scopeDigest(scope: { readonly project: string; readonly env: string; readonly policyRevision: string; readonly targets: ReadonlyMap<string, unknown> }): string {
  return digest({ project: scope.project, env: scope.env, policyRevision: scope.policyRevision, targets: [...scope.targets.keys()].sort() });
}
