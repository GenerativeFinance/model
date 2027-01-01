/**
 * Joins a case with the receipts of session D's release jobs. A release in the receipts is what the connector did. A
 * deployment in the provider's list is what happened. Where the two differ, someone changed something another way, or a job
 * did not do what it recorded.
 *
 * It finds what fits together in time and says how to test it. It proves no cause and carries nothing out.
 */
import { HOUR, MINUTE, byText, digest, instant } from "../metrics/basics.ts";
import type { Receipt, State } from "../release/journal.ts";
import type { CaseFile } from "./case.ts";
import type { Deployment } from "../metrics/readings.ts";
import { failureOnset, servingRelease, type Cause, type Hypothesis } from "./causes.ts";
import { deploymentOf, type Snapshot } from "./observe.ts";
import { queueChangeHold, type RemediationPlan } from "./remediation.ts";

export interface ReleaseStep {
  readonly ref: string;
  readonly step: string;
  readonly at: number;
  /** Version that the provider named for an upload. */
  readonly version: string | null;
}

export interface ReleaseJob {
  readonly job: string;
  readonly state: State;
  readonly reason: string;
  /** Null when the receipts were read. Otherwise why they cannot be used. */
  readonly damaged: string | null;
  readonly open: boolean;
  readonly steps: readonly ReleaseStep[];
  /** Commands whose answer never came. */
  readonly unresolved: readonly string[];
  readonly recovers: string | null;
  readonly from: number;
  readonly to: number;
  readonly head: string | null;
}

export interface JobSource {
  jobs(): readonly string[];
  /** `Journal.read` of session D. It throws when a receipt was altered. */
  read(job: string): readonly Receipt[];
}

const DONE: readonly State[] = ["verified", "failed", "halted"];

/** A damaged job stays in the list, because "nothing was released" would be the wrong conclusion. */
export function releaseJobs(source: JobSource, refOf: (change: string) => string | null): ReleaseJob[] {
  return source.jobs().map((job): ReleaseJob => {
    const lost = (damaged: string): ReleaseJob => ({ job, state: "unknown_effect", reason: damaged, damaged, open: true, steps: [], unresolved: [], recovers: null, from: 0, to: 0, head: null });
    let receipts: readonly Receipt[];
    try { receipts = source.read(job); } catch { return lost("receipts_unreadable"); }
    const last = receipts.at(-1), first = receipts[0];
    if (!last || !first) return lost("receipts_missing");
    const steps: ReleaseStep[] = [], unresolved: string[] = [];
    for (const [i, receipt] of receipts.entries()) {
      if (receipt.to !== "dispatched" || receipt.change === null) continue;
      const answer = receipts[i + 1], version = answer?.facts["version"] ?? receipts[i + 2]?.facts["version"], ref = refOf(receipt.change);
      if (ref === null) continue;
      // A later read may have settled a lost answer. Then the job went on to `verifying`.
      if (!answer || (answer.to === "unknown_effect" && receipts[i + 2]?.to !== "verifying")) unresolved.push(`${ref}:${receipt.reason}`);
      steps.push({ ref, step: receipt.reason, at: instant(receipt.at), version: typeof version === "string" ? version : null });
    }
    const recovers = receipts.find((r) => r.to === "authorized")?.facts["recovers"];
    return {
      job, state: last.to, reason: last.reason, damaged: null, open: !DONE.includes(last.to), steps, unresolved: last.to === "verified" ? [] : unresolved,
      recovers: typeof recovers === "string" ? recovers : null, from: instant(first.at), to: instant(last.at), head: last.digest,
    };
  });
}

export type FactorKind =
  | "deployment_change" | "configuration_change" | "application_failure" | "dependency_failure" | "queue_congestion" | "database_error"
  | "usage_spike" | "readiness" | "permission_change" | "telemetry_gap";

export interface Factor {
  readonly kind: FactorKind;
  readonly ref: string;
  readonly at: number | null;
  /** Compared with the first symptom that has a time. */
  readonly order: "before" | "with_or_after" | "undated";
  /** Set for a deployment. `no_receipt`: it did not come from a job of this connector. */
  readonly receipt: "matched" | "no_receipt" | "not_known" | null;
  readonly job: string | null;
}

export interface HypothesisTest {
  readonly cause: Cause;
  readonly ref: string;
  readonly statement: string;
  /** The read that decides it, what would speak for it, and what against. */
  readonly read: string;
  readonly supports: readonly string[];
  readonly refutes: readonly string[];
  /** Predictions that nobody could check yet. While an essential one is open, the cause must not be acted on. */
  readonly open: readonly string[];
  readonly status: "supported" | "open" | "refuted";
}

export interface Correlation {
  readonly case: string;
  readonly onset: number | null;
  readonly factors: readonly Factor[];
  readonly tests: readonly HypothesisTest[];
  readonly jobs: readonly { readonly job: string; readonly state: State; readonly unresolved: number; readonly head: string | null }[];
  /** Reasons why nobody should change this environment before a person has looked. */
  readonly holds: readonly string[];
  readonly established: false;
  readonly digest: string;
}

const BEFORE = 2 * HOUR, SLACK = 5 * MINUTE, NEAR = 2 * MINUTE;
const FROM_CODE: Readonly<Record<string, FactorKind>> = {
  settings_changed: "configuration_change", permission_changed: "permission_change", exception: "application_failure", exceeded_cpu: "application_failure",
  exceeded_memory: "application_failure", exceeded_wall_time: "application_failure", binding_missing: "configuration_change", permission_denied: "application_failure",
  dependency_timeout: "dependency_failure", dependency_error: "dependency_failure", database_error: "database_error", queue_retry: "queue_congestion", queue_dead_letter: "queue_congestion",
};
const FROM_SYMPTOM: Readonly<Record<string, FactorKind>> = {
  errors: "application_failure", backlog: "queue_congestion", usage_spike: "usage_spike", not_ready: "readiness", unavailable: "readiness", binding: "configuration_change",
  release_mismatch: "deployment_change", telemetry_gap: "telemetry_gap", latency: "application_failure",
};

const test = (h: Hypothesis): HypothesisTest => {
  const named = (holds: boolean | null): string[] => h.predictions.filter((p) => p.holds === holds).map((p) => p.name);
  return {
    cause: h.cause, ref: h.ref, statement: h.counterfactual, read: `${h.nextStep}:${h.ref}`, supports: named(true), refutes: named(false), open: named(null),
    status: h.ruledOut ? "refuted" : named(null).length ? "open" : "supported",
  };
};

/** Same service, same minutes, and the same version whenever the receipts name one. */
function jobOf(jobs: readonly ReleaseJob[], ref: string, d: Deployment): ReleaseJob | undefined {
  return jobs.find((j) => {
    const mine = j.steps.filter((s) => s.ref === ref), versions = mine.flatMap((s) => (s.version === null ? [] : [s.version]));
    return mine.some((s) => Math.abs(s.at - d.at) <= NEAR) && (versions.length === 0 || d.versions.some((v) => versions.includes(v.version)));
  });
}

/**
 * Recent deployments that no job of this connector explains, also while everything is well. Null when the receipts cannot
 * be read, because then nobody knows.
 */
export function unrecordedDeployments(snapshot: Snapshot, jobs: readonly ReleaseJob[] | null): string[] | null {
  if (jobs === null || jobs.some((j) => j.damaged !== null)) return null;
  return [...snapshot.services].flatMap(([ref, facts]) => (deploymentOf(facts)?.deployments ?? []).some((d) => d.at >= snapshot.at - BEFORE && d.at <= snapshot.at && !jobOf(jobs, ref, d)) ? [ref] : []).sort(byText);
}

/** `jobs` is null when the receipts could not be read at all. Then no deployment is called unrecorded. */
export function correlate(snapshot: Snapshot, file: CaseFile, jobs: readonly ReleaseJob[] | null): Correlation {
  const dated = file.symptoms.flatMap((s) => (s.onset === null ? [] : [s.onset]));
  const onset = dated.length ? Math.min(...dated) : null;
  const factors = new Map<string, Factor>();
  const add = (kind: FactorKind, ref: string, at: number | null, receipt: Factor["receipt"] = null, job: string | null = null): void => {
    const key = `${kind}|${ref}|${receipt === null ? "" : at}`, known = factors.get(key);
    // The first time counts. Later repeats say nothing new about the order.
    if (known && (known.at !== null && (at === null || known.at <= at))) return;
    factors.set(key, { kind, ref, at, order: at === null || onset === null ? "undated" : at <= onset + SLACK ? "before" : "with_or_after", receipt, job });
  };
  const damaged = jobs === null || jobs.some((j) => j.damaged !== null);
  const holds = new Set<string>();
  for (const ref of file.refs) {
    const facts = snapshot.services.get(ref);
    const anchor = failureOnset(file.symptoms.filter((symptom) => symptom.ref === ref)) ?? onset;
    for (const d of deploymentOf(facts)?.deployments ?? []) {
      if (d.at > snapshot.at) continue;
      if (anchor !== null && (d.at > anchor + SLACK || d.at < anchor - BEFORE)) continue;
      if (anchor === null && d.at < snapshot.at - BEFORE) continue;
      const job = jobOf(jobs ?? [], ref, d);
      const receipt = job ? "matched" : damaged ? "not_known" : "no_receipt";
      if (receipt === "no_receipt") holds.add(`deployment_without_receipt:${ref}`);
      add("deployment_change", ref, d.at, receipt, job?.job ?? null);
    }
    if (snapshot.services.get(ref)?.spec.kind === "external") add("dependency_failure", ref, null);
  }
  for (const s of file.symptoms) add(FROM_SYMPTOM[s.kind] ?? "application_failure", s.ref, s.onset);
  for (const e of snapshot.timeline.entries) {
    if (e.skewed || e.observedTime > snapshot.at || e.eventTime >= snapshot.at || e.eventTime >= snapshot.timeline.window.to || e.eventTime < snapshot.timeline.window.from) continue;
    const kind = FROM_CODE[e.code];
    if (kind && file.refs.includes(e.ref) && (onset === null || e.eventTime >= onset - BEFORE)) add(kind, e.ref, e.eventTime);
  }
  if (jobs === null) holds.add("release_receipts_unavailable");
  const mine = (jobs ?? []).filter((j) => j.damaged !== null || j.steps.some((s) => file.refs.includes(s.ref)));
  for (const job of mine) {
    if (job.damaged !== null) holds.add(`release_receipts_damaged:${job.job.slice(0, 12)}`);
    else if (job.unresolved.length) holds.add(`release_effect_unknown:${job.job.slice(0, 12)}`);
    else if (job.open) holds.add(`release_in_progress:${job.job.slice(0, 12)}`);
  }
  const { leading, alternatives } = file.diagnosis;
  const body = {
    case: file.fingerprint, onset,
    factors: [...factors.values()].sort((a, b) => (a.at ?? Infinity) - (b.at ?? Infinity) || byText(a.kind, b.kind) || byText(a.ref, b.ref)),
    tests: [leading, ...alternatives].flatMap((h) => (h ? [test(h)] : [])),
    jobs: mine.map((j) => ({ job: j.job, state: j.state, unresolved: j.unresolved.length, head: j.head })), holds: [...holds].sort(), established: false,
  } as const;
  return { ...body, digest: digest(body) };
}

export type ProposalProblem =
  | "plan_altered" | "other_case" | "claims_execution" | "cause_not_determined" | "cause_not_supported" | "essential_evidence_open" | "wrong_service"
  | "active_version_differs" | "target_version_not_proven" | "change_does_not_fit_cause" | "environment_on_hold" | "tests_missing" | "rollback_missing"
  | "shared_queue" | "queue_consumer_evidence_incomplete";

const FITS: Readonly<Record<string, readonly Cause[]>> = { set_version: ["release", "configuration_mismatch"], set_binding: ["configuration_mismatch"], set_concurrency: ["queue_congestion"] };

/**
 * Checks a proposed repair against the evidence, whoever wrote it: this code, a model or a person. An empty list means that
 * the proposal may go to a reviewer. It never means that it may run.
 */
export function reviewProposal(plan: RemediationPlan, file: CaseFile, fingerprint: string, snapshot: Snapshot, correlation: Correlation, jobs: readonly ReleaseJob[] | null): ProposalProblem[] {
  const { digest: own, ...body } = plan;
  const problems = new Set<ProposalProblem>();
  if (digest(body) !== own) problems.add("plan_altered");
  if (plan.case !== fingerprint || correlation.case !== file.fingerprint) problems.add("other_case");
  if ((plan.executed as boolean) !== false) problems.add("claims_execution");
  const { change } = plan, { leading } = file.diagnosis;
  if (!change) return [...problems].sort();
  if (!leading) problems.add("cause_not_determined");
  else {
    if (leading.cause !== plan.cause) problems.add("cause_not_supported");
    if (leading.ref !== change.ref) problems.add("wrong_service");
    if (leading.predictions.some((p) => p.essential && p.holds !== true)) problems.add("essential_evidence_open");
    if (!FITS[change.kind]?.includes(leading.cause)) problems.add("change_does_not_fit_cause");
  }
  if (change.kind === "set_version") {
    const list = deploymentOf(snapshot.services.get(change.ref))?.deployments ?? [];
    const activeRelease = leading?.cause === "release" ? servingRelease(snapshot, change.ref, file.symptoms) : null;
    if (leading?.cause === "release" && activeRelease?.version !== change.from) problems.add("essential_evidence_open");
    if (list[0]?.versions.length !== 1 || list[0].versions[0]?.version !== change.from) problems.add("active_version_differs");
    // Proven means that it once served all traffic here before the trouble, or that a job read it back.
    const before = activeRelease?.at ?? correlation.onset;
    const served = list.some((d) => d.versions.length === 1 && d.versions[0]?.shareBps === 10_000 && d.versions[0].version === change.to && (before === null || d.at < before));
    const verified = jobs?.some((j) => j.state === "verified" && j.steps.some((s) => s.ref === change.ref && s.version === change.to)) ?? false;
    if (!served && !verified) problems.add("target_version_not_proven");
  }
  if (change.kind === "set_concurrency") {
    const hold = queueChangeHold(snapshot, change.ref);
    if (hold) problems.add(hold);
  }
  if (correlation.holds.length) problems.add("environment_on_hold");
  if (plan.tests.length === 0) problems.add("tests_missing");
  if (plan.rollback.length === 0) problems.add("rollback_missing");
  return [...problems].sort();
}
