/**
 * One report for the operator, for programs to read. It has nine sections, and each says whether its source could be read.
 * An unreadable source gives `unavailable` with a reason. It never gives an empty list that looks like good news.
 */
import { DAY, SignalError, byText, closed, count, digest, instant, record, stamp } from "../metrics/basics.ts";
import type { Coverage } from "../metrics/coverage.ts";
import type { Snapshot } from "../incident/observe.ts";
import type { Review } from "../incident/case.ts";
import type { Correlation, ReleaseJob } from "../incident/changes.ts";
import { gateProblems, type Mode, type PhaseEvidence } from "./autonomy.ts";
import type { JobResult } from "./finance/jobs.ts";
import { controllerMode } from "./monitor.ts";

export const SECTIONS = [
  "infrastructure_health", "specialist_jobs", "incidents", "pending_approvals", "active_releases", "usage", "cost", "qualification", "outstanding_evidence",
] as const;
export type SectionName = (typeof SECTIONS)[number];

export interface Section {
  readonly state: "known" | "partial" | "unavailable";
  readonly reasons: readonly string[];
  readonly items: readonly Readonly<Record<string, string | number | boolean | null | readonly string[]>>[];
}
export interface OperatorReport {
  readonly contract: "gefi.cloudflare.operator-report.v1";
  readonly project: string;
  readonly env: string;
  readonly at: string;
  readonly integration: "simulated";
  readonly qualifies: false;
  readonly mode: Mode;
  /** From the health report of the operational ledger. `stopped` also when it cannot be read. */
  readonly controller: "ready" | "read_only" | "stopped";
  readonly sections: Readonly<Record<SectionName, Section>>;
  /** What a person has to look at, as `section:subject:reason`. Empty is not a statement of health. */
  readonly attention: readonly string[];
  readonly digest: string;
}

export interface PendingApproval {
  readonly ref: string;
  readonly about: string;
  readonly askedAt: number;
  readonly expiresAt: number;
}
export interface EvidenceItem {
  readonly name: string;
  readonly state: "present" | "missing" | "not_run" | "simulated_only";
  readonly owner: string;
}

/** Null always means that the source could not be read. */
export interface ReportSources {
  readonly project: string;
  readonly env: string;
  readonly now: number;
  readonly mode: Mode;
  readonly snapshot: Snapshot | null;
  readonly coverage: readonly Coverage[] | null;
  readonly review: Review | null;
  readonly correlations: readonly Correlation[];
  readonly jobs: readonly JobResult[] | null;
  readonly approvals: readonly PendingApproval[] | null;
  readonly releases: readonly ReleaseJob[] | null;
  /** `gefi.model.ops-scorecard.v1`, `gefi.model.ops-limits.v1` and `gefi.model.health-report.v1`, as printed. */
  readonly scorecard: unknown;
  readonly limits: unknown;
  readonly health: unknown;
  readonly phase: PhaseEvidence | null;
  readonly evidence: readonly EvidenceItem[] | null;
}

const none = (reason: string): Section => ({ state: "unavailable", reasons: [reason], items: [] });
const section = (items: Section["items"], reasons: readonly string[] = []): Section => ({ state: reasons.length ? "partial" : "known", reasons: [...new Set(reasons)].sort(), items });
const HEALTH_AGE = 5 * 60_000;

/** The totals of the ledger, unchanged. A total with missing parts is a lower bound and is marked. */
function totals(scorecard: unknown): { usage: Section; cost: Section } {
  try {
    const card = record(scorecard);
    if (card["contract"] !== "gefi.model.ops-scorecard.v1" || !Array.isArray(card["rows"])) throw new SignalError("invalid", "scorecard_malformed");
    const rows = card["rows"].map((row) => record(row)), missing: string[] = [];
    const total = (row: Readonly<Record<string, unknown>>, name: string): { known: number; missing: number } => {
      const found = closed(row[name], ["known", "missing"]);
      const value = { known: count(found["known"]), missing: count(found["missing"]) };
      if (value.missing) missing.push(`${name}_not_measured`);
      return value;
    };
    const usage = rows.filter((r) => r["dimension"] === "all" || r["dimension"] === "model").map((row) => {
      const machine = total(row, "machine_ms"), inference = total(row, "inference_ms"), energy = total(row, "energy_mj");
      return {
        group: `${String(row["dimension"])}:${String(row["key"])}`, attempts: count(row["attempts"]), open_attempts: count(row["open_attempts"]), unsuccessful_attempts: count(row["unsuccessful_attempts"]),
        machine_ms: machine.known, machine_ms_missing: machine.missing, inference_ms: inference.known, inference_ms_missing: inference.missing, energy_mj: energy.known, energy_mj_missing: energy.missing,
      };
    });
    const usageReasons = missing.splice(0);
    const all = rows.find((r) => r["dimension"] === "all");
    if (!all) throw new SignalError("invalid", "scorecard_malformed");
    const hosted = total(all, "hosted_microusd"), unit = card["cost_per_accepted_task"], why = card["unit_cost_unavailable"];
    if ((unit === null) !== (typeof why === "string")) throw new SignalError("invalid", "scorecard_malformed");
    return {
      usage: section(usage, usageReasons),
      cost: section([{ hosted_microusd: hosted.known, hosted_missing: hosted.missing, cost_per_accepted_task_microusd: unit === null ? null : count(unit), unavailable: why as string | null }], [...missing, ...(why === null ? [] : [why as string])]),
    };
  } catch { return { usage: none("scorecard_unreadable"), cost: none("scorecard_unreadable") }; }
}

function limitItem(limits: unknown, now: number): { item: Section["items"][number] | null; reason: string | null } {
  try {
    const found = record(limits);
    if (found["contract"] !== "gefi.model.ops-limits.v1") return { item: null, reason: "limits_unreadable" };
    const expires = instant(found["expires_at"]), approval = found["hosted_approval"];
    return {
      item: { hosted_limit_microusd_per_day: count(found["hosted_microusd_per_day"]), hosted_approved: typeof approval === "string", limits_expire: stamp(expires) },
      reason: now >= expires ? "limits_expired" : null,
    };
  } catch { return { item: null, reason: "limits_unreadable" }; }
}

export function operatorReport(s: ReportSources): OperatorReport {
  const attention: string[] = [];
  const look = (name: SectionName, subject: string, reason: string): void => { attention.push(`${name}:${subject}:${reason}`); };
  const { now, snapshot, coverage, review, jobs, approvals, releases } = s;

  let infrastructure = none("no_snapshot");
  if (snapshot && coverage) {
    const items = [...snapshot.services].sort(([a], [b]) => byText(a, b)).map(([ref, facts]) => {
      const found = coverage.find((c) => c.ref === ref), claim = found?.healthClaim ?? "not_supported";
      // "Healthy" leaves this file only together with coverage that supports it.
      const state = facts.verdict.state === "healthy" && claim !== "supported" ? "unknown" : facts.verdict.state;
      if (state !== "healthy") look("infrastructure_health", ref, state);
      return { ref, state, observed_at: stamp(facts.verdict.at), coverage: found?.state ?? "none", indicators: [...new Set(found?.notes.map((n) => `${n.signal}:${n.indicator}`) ?? ["all:not_checked"])].sort() };
    });
    infrastructure = section(items, items.some((i) => i.state === "unknown") ? ["some_services_unknown"] : []);
  }
  const specialist = jobs === null ? none("job_results_unreadable") : section(jobs.map((j) => {
    if (j.escalate) look("specialist_jobs", j.job, j.reason);
    return { job: j.job, kind: j.kind, state: j.state, reason: j.reason, units_done: j.done.length, resumable: j.resumable, evaluation: j.evaluation, financial_correctness: j.financialCorrectness, calls: j.used.calls, microusd: j.used.microusd };
  }));
  const incidents = review === null ? none("no_review") : section(review.cases.map((c) => {
    const found = s.correlations.find((x) => x.case === c.fingerprint);
    look("incidents", c.fingerprint.slice(0, 12), c.disposition);
    return {
      case: c.fingerprint, disposition: c.disposition, services: c.refs, cause: c.diagnosis.leading?.cause ?? null, confidence: c.diagnosis.confidence, established: false,
      holds: found?.holds ?? ["not_compared_with_releases"], next: c.nextSteps.slice(0, 3),
    };
  }), review.untested.length ? ["alerts_not_testable"] : []);
  const pending = approvals === null ? none("approvals_unreadable") : section([...approvals].sort((a, b) => a.askedAt - b.askedAt || byText(a.ref, b.ref)).map((a) => {
    const expired = now >= a.expiresAt;
    look("pending_approvals", a.ref, expired ? "expired" : "waits_for_a_person");
    return { ref: a.ref, about: a.about, asked_at: stamp(a.askedAt), expires_at: stamp(a.expiresAt), expired };
  }));
  const active = releases === null ? none("release_receipts_unreadable") : section(releases.filter((r) => r.open || r.unresolved.length > 0 || now - r.to < DAY).map((r) => {
    if (r.damaged !== null || r.open || r.unresolved.length || r.state !== "verified") look("active_releases", r.job.slice(0, 12), r.damaged ?? (r.unresolved.length ? "effect_unknown" : r.state));
    return { job: r.job, state: r.damaged === null ? r.state : "unknown", reason: r.reason, services: [...new Set(r.steps.map((x) => x.ref))].sort(), unresolved: r.unresolved, readable: r.damaged === null };
  }), releases.some((r) => r.damaged !== null) ? ["receipts_damaged"] : []);
  const { usage, cost: spent } = totals(s.scorecard);
  const { item, reason } = limitItem(s.limits, now);
  const cost: Section = spent.state === "unavailable" ? spent : section([...spent.items, ...(item ? [item] : [])], [...spent.reasons, ...(reason ? [reason] : [])]);
  if (reason) look("cost", "limits", reason);
  // Always listed, and never "qualified": this connector cannot decide that.
  const problems = gateProblems(s.phase);
  const qualification = section([{ status: "not_qualified", open_gates: problems, decided_by: "independent_person" }], s.phase === null ? ["no_phase_evidence"] : []);
  const outstanding = s.evidence === null ? none("evidence_list_unreadable") : section(s.evidence.filter((e) => e.state !== "present").map((e) => {
    look("outstanding_evidence", e.name, e.state);
    return { name: e.name, state: e.state, owner: e.owner };
  }));
  const sections = {
    infrastructure_health: infrastructure, specialist_jobs: specialist, incidents, pending_approvals: pending, active_releases: active, usage, cost, qualification, outstanding_evidence: outstanding,
  } satisfies Record<SectionName, Section>;
  for (const name of SECTIONS) if (sections[name].state === "unavailable") look(name, "source", sections[name].reasons[0] ?? "unavailable");
  const controller = controllerMode(s.health, now, HEALTH_AGE);
  if (controller !== "ready") attention.push(`controller:operations:${controller}`);
  if (s.mode === "halted") attention.push("controller:automation:halted");
  const body = {
    contract: "gefi.cloudflare.operator-report.v1", project: s.project, env: s.env, at: stamp(now), integration: "simulated", qualifies: false, mode: s.mode, controller, sections,
    attention: [...new Set(attention)].sort(),
  } as const;
  return { ...body, digest: digest(body) };
}

/** For a program that receives a report. It refuses one that was changed, is incomplete or claims more than it may. */
export function readReport(raw: unknown): OperatorReport {
  const { digest: own, ...body } = closed(raw, ["contract", "project", "env", "at", "integration", "qualifies", "mode", "controller", "sections", "attention", "digest"]);
  const sections = closed(body["sections"], SECTIONS);
  if (body["contract"] !== "gefi.cloudflare.operator-report.v1" || body["integration"] !== "simulated" || body["qualifies"] !== false) throw new SignalError("invalid", "report_malformed");
  for (const each of Object.values(sections)) {
    const { state, reasons, items } = closed(each, ["state", "reasons", "items"]);
    if (!Array.isArray(items) || !Array.isArray(reasons) || (state === "known") !== (reasons.length === 0) || (state === "unavailable" && items.length > 0) || !["known", "partial", "unavailable"].includes(state as string)) throw new SignalError("invalid", "report_malformed");
  }
  if (digest(body) !== own) throw new SignalError("invalid", "report_altered");
  return raw as OperatorReport;
}
