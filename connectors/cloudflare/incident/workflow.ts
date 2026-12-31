import { SignalError, digest } from "../metrics/basics.ts";
import { review, type CaseFile } from "./case.ts";
import { draftIssue, type IssueDraft } from "./draft.ts";
import type { Snapshot } from "./observe.ts";
import { applyToDeclared, planRemediation, validateChange, verifyRecovery, type DeclaredService, type RecoveryCheck, type RemediationPlan } from "./remediation.ts";

export const STEPS = ["detect", "collect_evidence", "identify_causes", "plan", "draft_issue", "prepare_change", "validate", "simulate", "verify_recovery", "record"] as const;
export type Step = (typeof STEPS)[number];

export interface StepRecord {
  readonly step: Step;
  readonly state: "done" | "failed" | "not_run";
  readonly reason: string | null;
  readonly digest: string | null;
}

/** Runs a change against a copy of the world, never against a provider. */
export interface Simulator {
  readonly simulated: true;
  reproduces(file: CaseFile): Promise<boolean>;
  run(declared: ReadonlyMap<string, DeclaredService>): Promise<{ readonly after: Snapshot; readonly changedAt: number }>;
}

/** What was learned, without text from logs or models. It is a candidate: only a person's review makes it reusable. */
export interface LearningRecord {
  readonly case: string;
  readonly cause: string;
  readonly confidence: string;
  readonly symptoms: readonly string[];
  readonly change: string | null;
  readonly outcome: "simulated_recovery" | "simulated_failure" | "unconfirmed" | "no_change_proposed";
  readonly missing: readonly string[];
  readonly planDigest: string;
  readonly simulated: true;
  readonly reviewed: false;
}

export interface WorkflowResult {
  readonly steps: readonly StepRecord[];
  readonly plan: RemediationPlan;
  readonly draft: IssueDraft;
  readonly proposed: ReadonlyMap<string, DeclaredService> | null;
  readonly recovery: RecoveryCheck | null;
  readonly record: LearningRecord;
  readonly handoff: {
    readonly project: string;
    readonly environment: string;
    readonly window: Snapshot["window"];
    readonly evidence: string;
    readonly baseline: string;
    readonly plan: string;
    readonly draft: string;
    readonly authority: "draft_only";
    readonly requiredApprovals: readonly string[];
    readonly verification: readonly string[];
    readonly observer: string;
  };
  readonly digest: string;
}

export interface WorkflowInput {
  readonly file: CaseFile;
  readonly fingerprint: string;
  readonly snapshot: Snapshot;
  readonly declared: ReadonlyMap<string, DeclaredService>;
  readonly versions: ReadonlySet<string>;
  readonly owner: string;
  readonly repository: string;
  readonly actor: string;
  readonly observer: string;
  readonly simulator: Simulator;
}

/** The ten supervised steps. The result is a draft, a proposed state and a simulated outcome. Nothing is sent or changed. */
export async function rehearse(input: WorkflowInput): Promise<WorkflowResult> {
  const { file, snapshot, declared, simulator, fingerprint } = input;
  if (simulator.simulated !== true) throw new SignalError("denied", "simulator_required");
  const observed = review(snapshot).cases.find((item) => item.fingerprint === file.fingerprint);
  if (!observed || digest(observed) !== digest(file)) throw new SignalError("denied", "incident_snapshot_mismatch");
  const steps: StepRecord[] = [];
  const note = (step: Step, state: StepRecord["state"], reason: string | null, content: unknown = null): void => {
    steps.push({ step, state, reason, digest: content === null ? null : digest(content) });
  };
  note("detect", "done", null, file.symptoms);
  note("collect_evidence", "done", file.gaps.length ? "with_gaps" : null, file.evidence);
  note("identify_causes", "done", file.diagnosis.leading ? null : "undetermined", file.diagnosis);
  const plan = planRemediation(file, fingerprint, snapshot, declared, input.owner);
  note("plan", "done", plan.withheld, plan.digest);
  const draft = draftIssue(file, fingerprint, plan, input.repository, true);
  note("draft_issue", "done", "not_submitted", draft.digest);

  let proposed: Map<string, DeclaredService> | null = null;
  let recovery: RecoveryCheck | null = null;
  let failed: string | null = plan.change ? null : (plan.withheld ?? "no_change");
  const skip = (step: Step): void => note(step, "not_run", failed);
  if (failed) { skip("prepare_change"); skip("validate"); skip("simulate"); skip("verify_recovery"); } else {
    proposed = applyToDeclared(plan, declared);
    note("prepare_change", "done", null, [...proposed]);
    const problems = validateChange(plan, declared, input.versions);
    const reproduced = problems.length === 0 && (await simulator.reproduces(file));
    if (!reproduced) failed = problems[0] ?? "symptom_not_reproduced";
    note("validate", failed ? "failed" : "done", failed);
    if (failed) { skip("simulate"); skip("verify_recovery"); } else {
      const { after, changedAt } = await simulator.run(proposed);
      note("simulate", "done", "simulated", changedAt);
      recovery = verifyRecovery(file, snapshot, after, changedAt, { actor: input.actor, observer: input.observer }, true);
      note("verify_recovery", recovery.result === "recovered" ? "done" : "failed", recovery.result, recovery);
    }
  }
  const record: LearningRecord = {
    case: fingerprint, cause: plan.cause, confidence: file.diagnosis.confidence, symptoms: file.symptoms.map((s) => `${s.ref}:${s.kind}`),
    change: plan.change?.kind ?? null,
    outcome: !plan.change ? "no_change_proposed" : recovery?.result === "recovered" ? "simulated_recovery" : recovery?.result === "not_recovered" ? "simulated_failure" : "unconfirmed",
    missing: file.diagnosis.missing, planDigest: plan.digest, simulated: true, reviewed: false,
  };
  note("record", "done", null, record);
  const handoff = {
    project: file.project, environment: file.env, window: snapshot.window, evidence: file.evidence, baseline: plan.baseline,
    plan: plan.digest, draft: draft.digest, authority: "draft_only", requiredApprovals: plan.approvals,
    verification: plan.change ? [...plan.tests, "compare_complete_matched_windows"] : file.nextSteps, observer: input.observer,
  } as const;
  return { steps, plan, draft, proposed, recovery, record, handoff, digest: digest({ steps, record, handoff }) };
}
