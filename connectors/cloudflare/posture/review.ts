/**
 * What a person needs before acting on findings: that they really follow from the evidence, which of them have one
 * common cause, and which of them have been seen only once.
 */
import { canonical, digest } from "../policy/canonical.ts";
import type { Profile, References } from "../identity/profile.ts";
import { Denied } from "../policy/reasons.ts";
import { seconds, stamp } from "../policy/shape.ts";
import type { Caller, Ledger } from "../policy/ledger.ts";
import type { Env } from "../policy/shape.ts";
import { type Assessment, assess, type Finding, isCurrent } from "./assess.ts";
import { SNAPSHOT } from "./model.ts";

/**
 * Check an assessment that somebody else stored or sent. The rules are deterministic, so they are run again on the same
 * evidence at the same time. An added, removed or edited finding, a better coverage or other evidence is refused.
 */
export function validate(profile: Profile, references: References, stored: Assessment, snapshot: unknown, expected: unknown): Assessment {
  let again: Assessment;
  try {
    if (stored.snapshot_digest !== digest(snapshot) || stored.policy_digest !== digest(expected)) throw new Denied("integrity_failed");
    again = assess(profile, references, snapshot, expected, seconds(stored.assessed_at));
    if (canonical(again) !== canonical(stored)) throw new Denied("integrity_failed");
  } catch {
    throw new Denied("integrity_failed");
  }
  return again;
}

export interface ProposalRequest {
  readonly finding: string;
  readonly resource: string;
  readonly proposal_digest: string;
}

export interface ReviewProposal extends ProposalRequest {
  readonly contract: "gefi.cloudflare.posture-review.v1";
  readonly profile_digest: string;
  readonly policy_epoch: number;
  readonly assessment_digest: string;
  readonly review_digest: string;
  readonly project: string;
  readonly environment: Env;
  readonly snapshot_digest: string;
  readonly policy_digest: string;
  readonly expires_at: string;
  readonly instructions: string;
  readonly prerequisites: readonly string[];
  readonly verification: readonly string[];
  readonly requires: "human_approval";
}

interface ReviewEvidence {
  readonly assessment: Assessment;
  readonly snapshot: unknown;
  readonly expected: unknown;
}

/** Prepare review material for an exact update. The authenticated host supplies the current snapshot and policy.
 * Read-only, inferential, scope-level and multi-resource findings remain available for manual investigation.
 * The returned document grants no authorization. The normal plan and approval path must still check live state.
 */
export function reviewProposal(
  ledger: Pick<Ledger, "permitted">, references: References, caller: Caller,
  project: string, environment: Env, request: ProposalRequest,
  evidence: ReviewEvidence, now: number,
): ReviewProposal {
  const { profile, rules, epoch, at } = ledger.permitted(caller, project, environment);
  const target = references.resolve(profile, request.resource);
  const sensitive = profile.principals.some((p) => p.id === caller.principal.id && p.kind === caller.principal.kind && p.sensitive);
  if (!sensitive || target.type !== "resource" || target.resource.access !== "modify" ||
      !rules.some((r) => r.operation === "update" && r.kind === target.kind)) throw new Denied("operation_denied");

  const assessment = validate(profile, references, evidence.assessment, evidence.snapshot, evidence.expected);
  const checkedAt = Math.max(now, at);
  if (!isCurrent(assessment, checkedAt)) throw new Denied("snapshot_stale");
  if (checkedAt >= seconds(profile.expires_at)) throw new Denied("profile_expired");
  const matches = assessment.findings.filter((f) => f.id === request.finding && f.resource === target.ref &&
    f.remediation.proposal_digest === request.proposal_digest);
  if (matches.length !== 1) throw new Denied("plan_mismatch");
  const finding = matches[0]!;
  // The effective Access session may come from an attached policy, whose identity is absent in this assessment.
  const supported = (target.kind === "dns_record" && finding.rule === "dns-exposure") ||
    (target.kind === "worker" && finding.rule === "worker-bindings" && ["workers_dev#public", "preview_urls#public"].includes(finding.subject));
  if (!supported || finding.coverage !== "complete" || finding.confidence !== "high" || finding.exception.state === "active") {
    throw new Denied("operation_denied");
  }
  const { sections } = SNAPSHOT(evidence.snapshot);
  const observations = target.kind === "dns_record" ? sections.dns.items : sections.workers.items;
  if (observations.filter((item) => item.ref === target.ref).length !== 1) throw new Denied("plan_mismatch");
  const body: Omit<ReviewProposal, "review_digest"> = {
    contract: "gefi.cloudflare.posture-review.v1",
    profile_digest: digest(profile), policy_epoch: epoch, assessment_digest: digest(assessment),
    finding: finding.id, resource: target.ref, proposal_digest: finding.remediation.proposal_digest,
    project, environment, snapshot_digest: assessment.snapshot_digest, policy_digest: assessment.policy_digest,
    expires_at: stamp(Math.min(seconds(assessment.expires_at), seconds(profile.expires_at))), instructions: finding.remediation.proposal, prerequisites: finding.remediation.prerequisites,
    verification: finding.verification, requires: finding.remediation.requires,
  };
  return { ...body, review_digest: digest(body) };
}

/** Rebuild stored review material against the authenticated host's current evidence and authority. */
export function verifyReviewProposal(
  ledger: Pick<Ledger, "permitted">, references: References, caller: Caller,
  stored: ReviewProposal, evidence: ReviewEvidence, now: number,
): ReviewProposal {
  const current = reviewProposal(ledger, references, caller, stored.project, stored.environment, stored, evidence, now);
  if (current.policy_epoch !== stored.policy_epoch) throw new Denied("epoch_stale");
  if (canonical(current) !== canonical(stored)) throw new Denied("integrity_failed");
  return current;
}

export interface Problem {
  /** Stays the same over time, so that a ticket can follow it. */
  readonly id: string;
  readonly cause: string;
  /** The most severe finding. Its remediation is the one to begin with. */
  readonly lead: Finding;
  /** Findings that the same change is expected to end. They are listed, never dropped. */
  readonly also: readonly Finding[];
  /** `confirmed`: read directly, or inferred twice from two snapshots. `once`: inferred from one look. A person checks it first. */
  readonly certainty: "confirmed" | "once";
  /** True when a person accepted every one of them for a limited time. */
  readonly excepted: boolean;
}

const ORDER = ["critical", "high", "medium", "low"];
/** Several rules can see the same mistake. Two findings share a cause only when one change ends both. */
function causeOf(f: Finding): string {
  if (f.resource !== null && ["dns-exposure", "dns-origin-leak", "waf-reach", "access-reach"].includes(f.rule)) return `unproxied:${f.resource}:${f.rule.endsWith("-reach") ? f.subject : f.subject.split("#")[0]!}`;
  if (f.rule === "waf-coverage") return `waf:${f.subject.split("#")[0]!}`;
  return `${f.rule}:${f.resource ?? "-"}:${f.subject}`;
}

/** Group findings by cause, worst first. `earlier` is an assessment of an older snapshot of the same project. */
export function problems(now: Assessment, earlier: Assessment | null = null): Problem[] {
  if (earlier && (earlier.project !== now.project || earlier.environment !== now.environment ||
      earlier.snapshot_digest === now.snapshot_digest || earlier.assessed_at > now.assessed_at ||
      (earlier.profile_digest !== undefined && now.profile_digest !== undefined && earlier.profile_digest !== now.profile_digest))) throw new Denied("profile_conflict");
  const before = new Map(earlier && now.profile_digest !== undefined && now.profile_digest === earlier.profile_digest &&
    now.policy_digest === earlier.policy_digest ? earlier.findings.map((f) => [f.id, f]) : []);
  const repeated = (f: Finding) => {
    const old = before.get(f.id);
    return old?.rule_version === f.rule_version && old.evidence[0] !== undefined && f.evidence[0] !== undefined &&
      old.evidence[0].taken_at < f.evidence[0].taken_at;
  };
  const worse = (a: Finding, b: Finding): number => ORDER.indexOf(a.severity) - ORDER.indexOf(b.severity) || (a.id < b.id ? -1 : 1);
  const groups = Map.groupBy(now.findings, causeOf);
  return [...groups].map(([cause, all]): Problem => {
    // An accepted finding must not speak for one that nobody accepted.
    const open = all.filter((f) => f.exception.state !== "active");
    const [lead] = (open.length > 0 ? open : all).toSorted(worse) as [Finding];
    return {
      id: digest([now.project, now.environment, cause]), cause, lead, also: all.filter((f) => f !== lead).sort(worse), excepted: open.length === 0,
      certainty: all.some((f) => f.confidence === "high" || repeated(f)) ? "confirmed" : "once",
    }; // prettier-ignore
  }).sort((a, b) => Number(a.excepted) - Number(b.excepted) || worse(a.lead, b.lead));
}
