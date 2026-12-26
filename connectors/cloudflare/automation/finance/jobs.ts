/**
 * Supervision of financial jobs: model runs, backtests, scenarios, reports and dataset checks. The supervisor watches
 * inputs, permission, version, cost and time. It never calculates, and it never says that a result is right.
 *
 * Only simulated engines are accepted. A healthy platform is no evidence for a number, so the result keeps the two apart.
 */
import { SignalError, count, digest } from "../../metrics/basics.ts";
import { UNMEASURED, type Attempt, type Failure, type LedgerOutcome, type Stage } from "../ledger.ts";

export const KINDS = ["model_execution", "backtest", "scenario_analysis", "report_generation", "dataset_validation"] as const;
export type JobKind = (typeof KINDS)[number];

export interface JobSpec {
  readonly id: string;
  readonly kind: JobKind;
  readonly project: string;
  /** An exact version. There is no `latest`. */
  readonly model: { readonly id: string; readonly version: string; readonly card: string };
  /** Which data, as known at which time. */
  readonly vintage: { readonly dataset: string; readonly asOf: number; readonly digest: string };
  readonly permission: { readonly receipt: string; readonly dataset: string; readonly project: string; readonly expiresAt: number };
  /** The engine that owns the numbers. */
  readonly owner: { readonly engine: string; readonly version: string; readonly operation: string };
  /** One entry for each part of the work: a fold, a scenario, a section or a check. */
  readonly units: readonly JobUnit[];
  readonly limits: { readonly calls: number; readonly milliseconds: number; readonly microusd: number; readonly approval: string | null };
  readonly use: "engineering_rehearsal" | "qualified_use";
}
export interface JobUnit {
  readonly name: string;
  readonly parameters: Readonly<Record<string, string>>;
  /** Backtest: the newest time whose data this fold may know. */
  readonly cutoff: number | null;
  readonly inputAsOf: number;
}

export interface EngineAnswer {
  readonly engine: string;
  readonly version: string;
  /** Digest of what the engine says it was given. */
  readonly inputs: string;
  readonly output: string;
  readonly calls: number;
  readonly milliseconds: number;
  /** Null when nobody knows. */
  readonly microusd: number | null;
}
export class EngineFailure extends Error {
  readonly kind: "unavailable" | "calculation_failed";
  constructor(kind: "unavailable" | "calculation_failed") {
    super(kind);
    this.kind = kind;
  }
}

export interface JobPorts {
  readonly simulated: true;
  now(): number;
  permission(receipt: string): Promise<"stands" | "withdrawn">;
  /** The version in use. Null when the model is unknown or withdrawn. */
  version(model: string): Promise<string | null>;
  calculate(spec: JobSpec, unit: JobUnit): Promise<EngineAnswer>;
  /** Digest of an evaluation that an independent person accepted for exactly this version. */
  evaluation(model: string, version: string): Promise<string | null>;
  /** Null while work may go on. */
  halted(): string | null;
  /** Must be durable before it returns. */
  checkpoint(stage: Stage): Promise<void>;
}

export type JobReason =
  | "all_units_done" | "permission_withdrawn" | "permission_expired" | "permission_unreadable" | "permission_mismatch" | "model_version_stale" | "model_unavailable" | "cost_limit"
  | "cost_unknown" | "call_limit" | "time_limit" | "engine_unavailable" | "calculation_failed" | "calculation_owner_mismatch" | "inputs_mismatch" | "not_reproducible"
  | "future_data" | "evaluation_missing" | "halted" | "checkpoint_failed" | "resume_mismatch" | "process_lost";

export interface JobResult {
  readonly job: string;
  readonly kind: JobKind;
  readonly state: "completed" | "refused" | "halted" | "interrupted" | "failed";
  readonly reason: JobReason;
  readonly binding: string;
  readonly done: readonly Stage[];
  /** Digest over all outputs. Null unless every unit is done and the permission still stands. */
  readonly output: string | null;
  /** An interrupted job may be continued from here, if a person agrees. */
  readonly resumable: boolean;
  readonly escalate: boolean;
  readonly evaluation: "accepted_elsewhere" | "missing" | "not_checked";
  /** This code cannot know it, whatever happened. */
  readonly financialCorrectness: "not_assessed";
  readonly infrastructureIsEvidence: false;
  readonly used: { readonly calls: number | null; readonly milliseconds: number | null; readonly microusd: number | null };
  readonly simulated: true;
  readonly digest: string;
}

const REASON: Readonly<Record<Exclude<JobReason, "all_units_done">, readonly [JobResult["state"], LedgerOutcome, Failure]>> = {
  permission_withdrawn: ["halted", "cancelled", "permission_withdrawn"], permission_expired: ["halted", "cancelled", "permission_withdrawn"],
  permission_unreadable: ["halted", "cancelled", "permission_withdrawn"], permission_mismatch: ["refused", "refused", "refused"],
  model_version_stale: ["halted", "cancelled", "halted"], model_unavailable: ["halted", "cancelled", "halted"], cost_limit: ["halted", "cancelled", "limit_reached"],
  cost_unknown: ["halted", "cancelled", "limit_reached"], call_limit: ["halted", "cancelled", "limit_reached"], time_limit: ["halted", "timed_out", "limit_reached"],
  engine_unavailable: ["interrupted", "cancelled", "interrupted"], calculation_failed: ["failed", "failed", "invalid_result"], calculation_owner_mismatch: ["failed", "failed", "invalid_result"],
  inputs_mismatch: ["failed", "failed", "invalid_result"], not_reproducible: ["failed", "failed", "not_verified"], future_data: ["refused", "refused", "refused"],
  evaluation_missing: ["refused", "refused", "refused"], halted: ["halted", "cancelled", "halted"], checkpoint_failed: ["halted", "cancelled", "unavailable"], resume_mismatch: ["refused", "refused", "refused"],
  process_lost: ["interrupted", "lost", "interrupted"],
};

/** Everything that decides the result. A different value anywhere is another job, whose checkpoints cannot be used here. */
export function bindingOf(spec: JobSpec): string {
  const { project, kind, model, vintage, permission, owner, units } = spec;
  return digest({ project, kind, model, vintage, permission: { receipt: permission.receipt, dataset: permission.dataset }, owner, units });
}
export const inputsOf = (spec: JobSpec, unit: JobUnit): string => digest({ vintage: spec.vintage, unit, operation: spec.owner.operation });

const SHA256 = /^[0-9a-f]{64}$/, EXACT = /^\d+\.\d+\.\d+$/;
export function checkSpec(spec: JobSpec): void {
  const { model, vintage, owner, units, limits, permission } = spec;
  const sound = KINDS.includes(spec.kind) && EXACT.test(model.version) && EXACT.test(owner.version) && SHA256.test(model.card) && SHA256.test(vintage.digest) && units.length > 0 && units.length <= 200
    && new Set(units.map((u) => u.name)).size === units.length && Boolean(permission.receipt) && Boolean(owner.engine) && Boolean(owner.operation)
    && units.every((u) => /^[a-z0-9][a-z0-9_-]{0,63}$/.test(u.name) && Number.isSafeInteger(u.inputAsOf) && (spec.kind !== "backtest" || u.cutoff !== null));
  if (!sound) throw new SignalError("invalid", "job_malformed");
  for (const value of [limits.calls, limits.milliseconds, limits.microusd]) count(value);
  if (limits.microusd > 0 && limits.approval === null) throw new SignalError("denied", "spending_not_approved");
}

/** `earlier` are the checkpoints of an interrupted try of the same binding. */
export async function superviseJob(spec: JobSpec, ports: JobPorts, earlier: { readonly binding: string; readonly done: readonly Stage[] } | null = null): Promise<JobResult> {
  if (ports.simulated !== true) throw new SignalError("denied", "simulated_engine_required");
  checkSpec(spec);
  const binding = bindingOf(spec), { limits, model, owner, permission, units, vintage } = spec;
  const done: Stage[] = [];
  let calls = 0, milliseconds = 0, microusd: number | null = 0, evaluation: JobResult["evaluation"] = "not_checked";
  const end = (reason: JobReason): JobResult => {
    const state = reason === "all_units_done" ? "completed" : REASON[reason][0];
    const body = {
      job: spec.id, kind: spec.kind, state, reason, binding, done: [...done], output: reason === "all_units_done" ? digest(done) : null,
      resumable: reason === "engine_unavailable" || reason === "halted", escalate: state !== "completed", evaluation,
      financialCorrectness: "not_assessed", infrastructureIsEvidence: false, used: { calls, milliseconds, microusd }, simulated: true,
    } as const;
    return { ...body, digest: digest(body) };
  };
  if (permission.dataset !== vintage.dataset || permission.project !== spec.project) return end("permission_mismatch");
  // A fold that knows later data, or an input newer than its own vintage, would look better than it is.
  if (units.some((u) => u.inputAsOf > vintage.asOf || (u.cutoff !== null && u.inputAsOf > u.cutoff))) return end("future_data");

  /** Asked before every unit and once more before the output is released. */
  const problem = async (): Promise<JobReason | null> => {
    if (ports.halted() !== null) return "halted";
    if (ports.now() >= permission.expiresAt) return "permission_expired";
    try { if ((await ports.permission(permission.receipt)) !== "stands") return "permission_withdrawn"; } catch { return "permission_unreadable"; }
    let current: string | null;
    try { current = await ports.version(model.id); } catch { return "model_unavailable"; }
    return current === null ? "model_unavailable" : current === model.version ? null : "model_version_stale";
  };
  const first = await problem();
  if (first) return end(first);
  let accepted: string | null = null;
  try { accepted = await ports.evaluation(model.id, model.version); } catch { /* Not readable is not there. */ }
  evaluation = accepted === null ? "missing" : "accepted_elsewhere";
  // Outputs of a simulated engine can never support qualified use, whatever evaluation exists.
  if (spec.use === "qualified_use") return end("evaluation_missing");
  if (earlier) {
    if (earlier.binding !== binding || earlier.done.some((s, i) => s.stage !== units[i]?.name || !SHA256.test(s.digest))) return end("resume_mismatch");
    done.push(...earlier.done);
  }

  const run = async (unit: JobUnit): Promise<string | { readonly stop: JobReason }> => {
    if (calls + 1 > limits.calls) return { stop: "call_limit" };
    let answer: EngineAnswer;
    try { answer = await ports.calculate(spec, unit); } catch (error) {
      calls += 1;
      return { stop: error instanceof EngineFailure && error.kind === "calculation_failed" ? "calculation_failed" : "engine_unavailable" };
    }
    calls += count(answer.calls); milliseconds += count(answer.milliseconds);
    microusd = microusd === null || answer.microusd === null ? null : microusd + count(answer.microusd);
    if (answer.engine !== owner.engine || answer.version !== owner.version) return { stop: "calculation_owner_mismatch" };
    if (answer.inputs !== inputsOf(spec, unit)) return { stop: "inputs_mismatch" };
    if (!SHA256.test(answer.output)) return { stop: "calculation_failed" };
    if (microusd === null) return { stop: "cost_unknown" };
    if (microusd > limits.microusd) return { stop: "cost_limit" };
    if (calls > limits.calls) return { stop: "call_limit" };
    return milliseconds > limits.milliseconds ? { stop: "time_limit" } : answer.output;
  };

  for (const [i, unit] of units.entries()) {
    if (i < done.length) continue;
    const stop = await problem();
    if (stop) return end(stop);
    const output = await run(unit);
    if (typeof output !== "string") return end(output.stop);
    // The owner of a number has to be deterministic. The first new unit is calculated twice to test that.
    if (i === (earlier?.done.length ?? 0)) {
      const again = await run(unit);
      if (typeof again !== "string") return end(again.stop);
      if (again !== output) return end("not_reproducible");
    }
    const stage = { stage: unit.name, digest: output };
    try { await ports.checkpoint(stage); } catch { return end("checkpoint_failed"); }
    done.push(stage);
  }
  return end((await problem()) ?? "all_units_done");
}

/**
 * For a job whose process went away. Only the durable checkpoints are known. What it used is unknown, so the cost is too.
 */
export function lostJob(spec: JobSpec, checkpoints: readonly Stage[]): JobResult {
  checkSpec(spec);
  const body = {
    job: spec.id, kind: spec.kind, state: "interrupted", reason: "process_lost", binding: bindingOf(spec), done: [...checkpoints], output: null, resumable: true, escalate: true,
    evaluation: "not_checked", financialCorrectness: "not_assessed", infrastructureIsEvidence: false, used: { calls: null, milliseconds: null, microusd: null }, simulated: true,
  } as const;
  return { ...body, digest: digest(body) };
}

/** The same job in the words of the operational ledger. */
export function jobAttempt(spec: JobSpec, result: JobResult): Attempt {
  const [, outcome, failure] = result.reason === "all_units_done" ? ([null, "succeeded", null] as const) : REASON[result.reason];
  return {
    source: "financial_job", task: spec.id, role: `financial:${spec.kind}`, model: `${spec.model.id}@${spec.model.version}`, inputs: { binding: result.binding }, stages: result.done,
    resumable: result.resumable, outcome, failure, reason: result.reason, calls: result.used.calls, usage: { ...UNMEASURED, hosted_microusd: result.used.microusd },
    evidence: [result.digest, spec.vintage.digest, spec.model.card], escalate: result.escalate,
  };
}

export interface RecoveryReading {
  /** Who looked. It must not be the principal that ran the job. */
  readonly reader: string;
  readonly permission: "stands" | "withdrawn" | "unreadable";
  readonly version: string | null;
  /** `healthClaim` of the services that the job needs. */
  readonly infrastructure: "supported" | "not_supported";
  /** From the ledger's own `resume_point`. */
  readonly checkpoint: Stage | null;
}
export interface RecoveryProposal {
  readonly job: string;
  readonly action: "resume" | "restart" | "none";
  readonly blockedBy: readonly string[];
  readonly decidedBy: "person";
  readonly effects: 0;
}

/** Read-only recovery: it looks at the state after a stop and suggests what a person could allow. It starts nothing. */
export function proposeRecovery(spec: JobSpec, result: JobResult, reading: RecoveryReading, actor: string): RecoveryProposal {
  const blocked: string[] = [];
  if (reading.reader === actor) blocked.push("reader_is_actor");
  if (reading.permission !== "stands") blocked.push(`permission_${reading.permission}`);
  if (reading.version === null) blocked.push("model_unavailable");
  else if (reading.version !== spec.model.version) blocked.push("new_version_needs_new_job");
  if (reading.infrastructure !== "supported") blocked.push("infrastructure_not_shown_healthy");
  if (["cost_limit", "cost_unknown", "call_limit", "time_limit"].includes(result.reason)) blocked.push("limits_need_a_decision");
  if (result.state === "failed" || result.state === "refused") blocked.push("cause_needs_a_correction");
  const propose = (action: RecoveryProposal["action"]): RecoveryProposal => ({ job: spec.id, action, blockedBy: [...new Set(blocked)].sort(), decidedBy: "person", effects: 0 });
  if (result.state === "completed" || blocked.length) return propose("none");
  const last = result.done.at(-1) ?? null;
  const same = last !== null && reading.checkpoint?.stage === last.stage && reading.checkpoint.digest === last.digest;
  return propose(result.resumable && same ? "resume" : "restart");
}
