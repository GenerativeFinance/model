/**
 * Hands the receipts of this connector to the operational ledger that GeFi Model already has (`gefi_model.ops`).
 *
 * That ledger decides about attempts, limits, stale workers and halts, and it alone adds up costs. Nothing here repeats
 * that. This file only translates: one receipt becomes the commands `start`, `checkpoint` and `finish`, which
 * `ledger_bridge.py` gives to the real `Operations` object.
 *
 * The ledger has no field for call counts or kinds of failure. Those go into an evidence document whose digest is stored
 * as a checkpoint, so the ledger still proves them and its contract stays as it is.
 */
import { SignalError, count, digest } from "../metrics/basics.ts";
import type { Receipt as ReleaseReceipt, State } from "../release/journal.ts";
import type { AuditRecord } from "../contracts/v1/ports.ts";
import type { HaltCause } from "./autonomy.ts";
import type { Receipt as EngineReceipt } from "./engine.ts";

export type Repo = "GenerativeFinance/model" | "GenerativeFinance/gefi";
export type LedgerOutcome = "succeeded" | "failed" | "cancelled" | "timed_out" | "refused" | "lost";
export const FAILURES = [
  "refused", "limit_reached", "permission_withdrawn", "unavailable", "timed_out", "partial_result", "invalid_result", "not_verified",
  "effect_unknown", "interrupted", "halted", "internal",
] as const;
export type Failure = (typeof FAILURES)[number];

/** Fields of the ledger's own `Usage`. Null means that nobody measured it, which is not zero. */
export interface Measured {
  readonly queue_ms: number | null;
  readonly inference_ms: number | null;
  readonly test_ms: number | null;
  readonly machine_ms: number | null;
  readonly energy_mj: number | null;
  readonly hosted_microusd: number | null;
}
export const UNMEASURED: Measured = Object.freeze({ queue_ms: null, inference_ms: null, test_ms: null, machine_ms: null, energy_mj: null, hosted_microusd: null });

export interface Stage {
  readonly stage: string;
  readonly digest: string;
}

/** One try, in words that every source shares. */
export interface Attempt {
  readonly source: "tool_call" | "automation" | "release" | "financial_job";
  readonly task: string;
  readonly role: string;
  readonly model: string | null;
  /** The exact task and inputs. A checkpoint may be used again only for the same ones. */
  readonly inputs: unknown;
  readonly stages: readonly Stage[];
  /** Whether a later try may go on from the last stage. A release never may: it needs its own approval. */
  readonly resumable: boolean;
  /** Null while it still runs. */
  readonly outcome: LedgerOutcome | null;
  readonly failure: Failure | null;
  readonly reason: string | null;
  /** Provider calls. Null when the source does not count them. */
  readonly calls: number | null;
  readonly usage: Measured;
  /** Digests of the receipts that this rests on. */
  readonly evidence: readonly string[];
  readonly escalate: boolean;
}

export interface Host {
  readonly repo: Repo;
  /** Commit of the connector's own code. */
  readonly build: string;
  readonly reservedMachineMs: number;
  readonly reservedHostedMicrousd: number;
  readonly hostedApproval: string | null;
}

export type Command =
  | {
    readonly op: "start"; readonly repo: Repo; readonly task_id: string; readonly run_id: string;
    readonly about: {
      readonly role: string; readonly model_id: string | null; readonly build: string; readonly binding: string;
      readonly reserved_machine_ms: number; readonly reserved_hosted_microusd: number; readonly hosted_approval: string | null;
    };
  }
  | { readonly op: "checkpoint"; readonly run_id: string; readonly stage: string; readonly state_digest: string }
  | { readonly op: "finish"; readonly run_id: string; readonly outcome: LedgerOutcome; readonly usage: Measured }
  | { readonly op: "halt"; readonly cause: "operator" | "limit" | "stale_worker" | "integrity" };

export interface AttemptEvidence {
  readonly contract: "gefi.cloudflare.attempt-evidence.v1";
  readonly run_id: string;
  readonly source: Attempt["source"];
  readonly calls: number | null;
  readonly failure: Failure | null;
  readonly reason: string | null;
  readonly escalate: boolean;
  /** Where another try may go on. Null when it has to start again. The ledger checks the inputs before it agrees. */
  readonly resume_from: Stage | null;
  readonly receipts: readonly string[];
  readonly simulated: true;
}

export const EVIDENCE_STAGE = "connector_evidence";
const NAME = /^[A-Za-z0-9][A-Za-z0-9._:/@+#-]{0,127}$/, SHA256 = /^[0-9a-f]{64}$/, CODE = /^[a-z][a-z0-9_]{0,63}$/;
const RESUMABLE: readonly LedgerOutcome[] = ["cancelled", "timed_out", "lost"];

/** The same receipt always gives the same run, so handing it over twice changes nothing. */
export function toLedger(attempt: Attempt, host: Host, attemptKey: string): { readonly commands: readonly Command[]; readonly evidence: AttemptEvidence | null } {
  const { outcome, failure, stages, usage } = attempt;
  const bad = (reason: string): never => { throw new SignalError("invalid", reason); };
  if (![attempt.task, attempt.role, ...stages.map((s) => s.stage)].every((name) => NAME.test(name)) || (attempt.model !== null && !NAME.test(attempt.model))) bad("ledger_name_malformed");
  if (!/^[0-9a-f]{40}$/.test(host.build) || ![...stages.map((s) => s.digest), ...attempt.evidence].every((d) => SHA256.test(d))) bad("ledger_digest_malformed");
  if (attempt.reason !== null && !CODE.test(attempt.reason)) bad("reason_malformed");
  if (stages.some((s) => s.stage === EVIDENCE_STAGE)) bad("stage_reserved");
  if (outcome === null ? failure !== null : (outcome === "succeeded") !== (failure === null)) bad("outcome_contradicts_failure");
  for (const value of [...Object.values(usage), attempt.calls]) if (value !== null) count(value);
  const run_id = `cf-${digest({ task: attempt.task, role: attempt.role, inputs: attempt.inputs, attemptKey }).slice(0, 40)}`;
  const commands: Command[] = [{
    op: "start", repo: host.repo, task_id: attempt.task, run_id,
    about: {
      role: attempt.role, model_id: attempt.model, build: host.build, binding: digest(attempt.inputs),
      reserved_machine_ms: count(host.reservedMachineMs), reserved_hosted_microusd: count(host.reservedHostedMicrousd), hosted_approval: host.hostedApproval,
    },
  }];
  const checkpoint = ({ stage, digest: state_digest }: Stage): void => { commands.push({ op: "checkpoint", run_id, stage, state_digest }); };
  stages.forEach(checkpoint);
  if (outcome === null) return { commands, evidence: null };
  const last = attempt.resumable && RESUMABLE.includes(outcome) ? (stages.at(-1) ?? null) : null;
  const evidence: AttemptEvidence = {
    contract: "gefi.cloudflare.attempt-evidence.v1", run_id, source: attempt.source, calls: attempt.calls, failure, reason: attempt.reason,
    escalate: attempt.escalate, resume_from: last, receipts: attempt.evidence, simulated: true,
  };
  checkpoint({ stage: EVIDENCE_STAGE, digest: digest(evidence) });
  // The ledger resumes from the newest checkpoint. That is the last real stage only when a second try may use it.
  if (last) checkpoint(last);
  commands.push({ op: "finish", run_id, outcome, usage });
  return { commands, evidence };
}

const CAUSE: Readonly<Partial<Record<HaltCause, Extract<Command, { op: "halt" }>["cause"]>>> = { operator: "operator", cost: "limit", lease_lost: "stale_worker" };
/** Stops all of GeFi Model, not only the connector. Only an operator can end that halt. The bridge adds this only when asked. */
export function haltCommand(cause: HaltCause): Command {
  return { op: "halt", cause: CAUSE[cause] ?? "integrity" };
}

const FROM_ERROR: Readonly<Record<Exclude<AuditRecord["outcome"], "started" | "ok">, readonly [LedgerOutcome, Failure]>> = {
  // An incomplete answer is not a finished task. A person may still use it, but nothing may count it as done.
  partial: ["failed", "partial_result"], invalid: ["refused", "refused"], denied: ["refused", "refused"], unavailable: ["failed", "unavailable"],
  rate_limited: ["failed", "limit_reached"], stale: ["failed", "invalid_result"], conflict: ["failed", "invalid_result"], timeout: ["timed_out", "timed_out"],
  unknown_effect: ["lost", "effect_unknown"], internal: ["failed", "internal"],
};

/** The two audit records of one tool call. Without the second one the outcome is unknown, never a success. */
export function fromToolCall(decision: AuditRecord, outcome: AuditRecord | null, task: string): Attempt {
  if (decision.requestId === null || decision.tool === null) throw new SignalError("invalid", "audit_record_incomplete");
  if (outcome && (outcome.phase !== "outcome" || outcome.requestId !== decision.requestId || outcome.tool !== decision.tool || outcome.requestDigest !== decision.requestDigest))
    throw new SignalError("invalid", "audit_records_do_not_match");
  const about = outcome?.outcome ?? "unknown_effect";
  if (about === "started") throw new SignalError("invalid", "audit_records_do_not_match");
  const [ledger, failure] = about === "ok" ? (["succeeded", null] as const) : FROM_ERROR[about];
  const evidence = [decision, outcome].flatMap((r) => (r ? [digest(r)] : []));
  return {
    source: "tool_call", task, role: decision.tool, model: null, inputs: { request: decision.requestDigest, operations: decision.operations, targets: decision.targets, policy: decision.policyRevision },
    stages: [], resumable: false, outcome: ledger, failure: outcome?.reason === "scope_revoked" ? "permission_withdrawn" : outcome?.reason === "budget_exhausted" ? "limit_reached" : failure,
    reason: outcome ? outcome.reason : "outcome_record_missing", calls: outcome?.costUnits ?? null, usage: UNMEASURED, evidence, escalate: about === "unknown_effect",
  };
}

/** One receipt of the runbook engine. A shadow run had no effect, so it is a finished decision and not a finished repair. */
export function fromAutomation(receipt: EngineReceipt, task: string): Attempt {
  const { digest: own, ...body } = receipt;
  if (digest(body) !== own) throw new SignalError("invalid", "receipt_altered");
  const [outcome, failure] = ({
    refused: ["refused", receipt.reason.startsWith("budget_") ? "limit_reached" : receipt.reason.startsWith("halted_") ? "halted" : "refused"],
    proposed: ["succeeded", null], would_run: ["succeeded", null], succeeded: ["succeeded", null],
    // A start is no end. Alone it says that nobody knows how the run ended.
    started: ["lost", "effect_unknown"], failed: ["failed", "internal"], unconfirmed: ["failed", "not_verified"],
  } as const)[receipt.result];
  return {
    source: "automation", task, role: `runbook:${receipt.runbook}`, model: null, inputs: { id: receipt.id, runbook: receipt.runbook, target: receipt.target, mode: receipt.mode },
    stages: [], resumable: false, outcome, failure, reason: receipt.reason, calls: receipt.calls, usage: UNMEASURED, evidence: [own], escalate: receipt.escalate,
  };
}

const RELEASE_END: Readonly<Partial<Record<State, readonly [LedgerOutcome, Failure | null]>>> = {
  verified: ["succeeded", null], failed: ["failed", "not_verified"], halted: ["cancelled", "halted"], unknown_effect: ["lost", "effect_unknown"],
};

/**
 * All receipts of one release job, as `Journal.read` returned them after checking the chain. The release journal stays the
 * record of the job itself. The ledger learns that the job took place, how it ended and which receipts prove it.
 */
export function fromRelease(receipts: readonly ReleaseReceipt[], task: string): Attempt {
  const last = receipts.at(-1);
  if (!last) throw new SignalError("invalid", "release_without_receipts");
  const [outcome, failure] = RELEASE_END[last.to] ?? [null, null];
  const refused = last.to === "failed" && !receipts.some((r) => r.to === "authorized");
  return {
    source: "release", task, role: "release", model: null, inputs: { job: last.job },
    // One checkpoint for each command that was sent. They show how far it came. They do not allow a second try.
    stages: receipts.filter((r) => r.to === "dispatched").map((r) => ({ stage: `release:${r.step ?? 0}:${r.reason}`, digest: r.digest })),
    resumable: false, outcome: refused ? "refused" : outcome, failure: refused ? "refused" : failure, reason: outcome === null ? null : last.reason,
    calls: null, usage: UNMEASURED, evidence: [last.digest], escalate: outcome !== null && outcome !== "succeeded",
  };
}

