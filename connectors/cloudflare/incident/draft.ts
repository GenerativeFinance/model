import { SignalError, digest, stamp } from "../metrics/basics.ts";
import type { CaseFile } from "./case.ts";
import type { RemediationPlan } from "./remediation.ts";

export interface IssueDraft {
  readonly repository: string;
  readonly title: string;
  readonly body: string;
  readonly dedupeKey: string;
  readonly digest: string;
}

export interface ExistingCase {
  readonly number: number;
  readonly dedupeKey: string;
  readonly open: boolean;
}

const LONGEST = 16_000;
/** Everything that a draft prints was built from fixed words, aliases, numbers and digests. This checks that again. */
const PLAIN = /^[\x20-\x7E\n]*$/;
const FORBIDDEN = [
  /https?:\/\//i, /@[A-Za-z0-9]/, /\b(?:\d{1,3}\.){3}\d{1,3}\b/, /\bBearer\b/i, /\bgh[pousr]_[A-Za-z0-9]{20,}/, /\b(?:sk|pk|rk)_(?:live|test)_/,
  /-----BEGIN/, /<[a-z!/]/i, /\beyJ[A-Za-z0-9_-]{10,}/,
];

export function sanitized(text: string): string {
  if (text.length > LONGEST || !PLAIN.test(text) || FORBIDDEN.some((rule) => rule.test(text))) throw new SignalError("invalid", "draft_not_sanitary");
  return text;
}

export function dedupeKey(project: string, fingerprint: string): string {
  return `cf-incident-${digest({ project, fingerprint }).slice(0, 24)}`;
}

const list = (items: readonly string[]): string => (items.length ? items.map((item) => `- ${item}`).join("\n") : "- none");
const words = (code: string): string => code.replaceAll("_", " ");

export function draftIssue(file: CaseFile, fingerprint: string, plan: RemediationPlan, repository: string, simulated: boolean): IssueDraft {
  const { diagnosis } = file;
  const lead = diagnosis.leading;
  const key = dedupeKey(file.project, fingerprint);
  const runtime = (file.runtime ?? []).slice(0, 8).map(({ ref, evidence }) => {
    const format = (reading: typeof evidence.cpu): string => reading.peak === null ? `unavailable (${words(reading.reason ?? "not_reported")})`
      : `${reading.peak.value} microseconds at ${stamp(reading.peak.at)}, ${words(reading.sampling)}, ${reading.coverageBps / 100}% coverage`;
    return `${ref}. Highest observed bucket p99 for CPU ${format(evidence.cpu)}. Wall duration ${format(evidence.wall)}.`;
  });
  const title = `[incident][${file.env}] ${file.refs[0] ?? "unknown"}: ${[...new Set(file.symptoms.map((s) => words(s.kind)))].join(", ")}`;
  const body = [
    simulated ? "**Simulated data. This describes no live service.**\n" : "",
    "## What was observed", list(file.symptoms.map((s) => `${s.ref}: ${words(s.kind)}, ${s.onset === null ? "start unknown" : `since ${stamp(s.onset)}`}`)),
    runtime.length ? `\n${list(runtime)}` : "",
    "\n## Possible causes",
    lead ? `Best supported: **${words(lead.cause)}** at ${lead.ref}. Confidence: ${diagnosis.confidence}. Support ${lead.lowBps / 100} % to ${lead.highBps / 100} % of the evidence weight.`
      : "No cause is supported well enough to name one.",
    "The evidence agrees with a cause. It does not prove it.",
    lead ? `\n${lead.counterfactual}` : "",
    "\nOther explanations:", list(diagnosis.alternatives.slice(0, 5).map((h) => `${words(h.cause)} at ${h.ref}: ${h.ruledOut ? "ruled out" : `${h.lowBps / 100} % to ${h.highBps / 100} %`}`)),
    "\n## Missing evidence", list(diagnosis.missing.slice(0, 20).map(words)),
    "\n## Timeline (UTC)", list(file.timeline.slice(0, 20).map((l) => `${l.at} ${l.ref}: ${words(l.what)}${l.version ? ` (revision ${l.version})` : ""}`)),
    "\n## Next steps", list(file.nextSteps.map(words)),
    "\n## Proposed repair",
    plan.change ? `\`${JSON.stringify(plan.change)}\`` : `No change is proposed: ${words(plan.withheld ?? "unknown")}.`,
    `\nBaseline: \`${plan.baseline}\``, `Plan: \`${plan.digest}\``, `Evidence: \`${file.evidence}\``, `Owner: ${plan.owner}`,
    "\nSteps:", list(plan.steps.map(words)), "\nTests:", list(plan.tests.map(words)), "\nRollback:", list(plan.rollback.map(words)), "\nNeeded first:", list(plan.approvals.map(words)),
    `\nCase key: ${key}`,
  ].filter((part) => part !== "").join("\n");
  const draft = { repository, title: sanitized(title), body: sanitized(body), dedupeKey: key };
  return { ...draft, digest: digest(draft) };
}

/** What a person approved. The verifier belongs to session B. A model can write this object, so on its own it grants nothing. */
export interface Approval {
  readonly reference: string;
  readonly action: "submit_issue";
  readonly repository: string;
  readonly draftDigest: string;
  readonly approver: string;
  readonly expiresAt: number;
}

export interface ApprovalPort {
  /** True only for an unused, independent, signed decision about exactly these values. It uses the approval up. */
  consume(approval: Approval, requester: string): Promise<boolean>;
}

/** A separately authorized writer for one repository. The connector ships none. */
export interface IssueWriter {
  readonly repository: string;
  find(key: string): Promise<ExistingCase | null>;
  create(draft: IssueDraft): Promise<number>;
}

export type Submission =
  | { readonly state: "draft_only"; readonly reason: string }
  | { readonly state: "duplicate"; readonly number: number }
  | { readonly state: "submitted"; readonly number: number }
  | { readonly state: "unknown_effect"; readonly reason: "reconcile_before_retry" };

export async function submitIssue(
  draft: IssueDraft, configured: string, requester: string, approval: Approval | null, approvals: ApprovalPort | null, writer: IssueWriter | null, now: number,
): Promise<Submission> {
  const stop = (reason: string): Submission => ({ state: "draft_only", reason });
  if (draft.repository !== configured) throw new SignalError("denied", "destination_not_configured");
  const { digest: claimed, ...content } = draft;
  if (digest(content) !== claimed) throw new SignalError("conflict", "draft_changed");
  sanitized(draft.title); sanitized(draft.body);
  if (!approval || !approvals) return stop("no_approval");
  if (!writer) return stop("no_writer");
  if (writer.repository !== configured) throw new SignalError("denied", "destination_not_configured");
  if (approval.action !== "submit_issue" || approval.repository !== configured || approval.draftDigest !== claimed) return stop("approval_for_something_else");
  if (now >= approval.expiresAt) return stop("approval_expired");
  if (approval.approver === requester) return stop("self_approval");
  let known;
  try { known = await writer.find(draft.dedupeKey); } catch { return stop("duplicate_search_failed"); }
  if (known) return { state: "duplicate", number: known.number };
  if (!(await approvals.consume(approval, requester))) return stop("approval_rejected");
  try {
    return { state: "submitted", number: await writer.create(draft) };
  } catch {
    // The issue may exist now. A second try could create another, so the next step is a search.
    try {
      const found = await writer.find(draft.dedupeKey);
      if (found) return { state: "submitted", number: found.number };
    } catch { /* The search failed too, so the effect stays unknown. */ }
    return { state: "unknown_effect", reason: "reconcile_before_retry" };
  }
}

export interface ChangeReview {
  readonly planDigest: string;
  readonly headSha: string;
  readonly reviewer: string;
  readonly verdict: "approved" | "rejected";
  readonly ci: "passed" | "failed" | "not_run";
}

/** Says whether a person may now decide about execution. It never decides, merges or deploys. */
export function readyForDecision(plan: RemediationPlan, author: string, headSha: string, found: ChangeReview | null): { readonly ready: boolean; readonly reason: string } {
  const no = (reason: string): { ready: false; reason: string } => ({ ready: false, reason });
  if (!plan.change) return no("nothing_to_execute");
  if (!found) return no("review_missing");
  if (found.planDigest !== plan.digest) return no("review_of_other_plan");
  if (found.headSha !== headSha) return no("head_changed_after_review");
  if (found.reviewer === author) return no("self_review");
  if (found.verdict !== "approved") return no("review_rejected");
  if (found.ci !== "passed") return no(`ci_${found.ci}`);
  return { ready: true, reason: "a_person_decides_about_execution" };
}
