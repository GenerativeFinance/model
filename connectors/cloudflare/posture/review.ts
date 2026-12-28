/**
 * What a person needs before acting on findings: that they really follow from the evidence, which of them have one
 * common cause, and which of them have been seen only once.
 */
import { canonical, digest } from "../policy/canonical.ts";
import type { Profile, References } from "../identity/profile.ts";
import { Denied } from "../policy/reasons.ts";
import { seconds } from "../policy/shape.ts";
import { type Assessment, assess, type Finding } from "./assess.ts";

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
  if (earlier && (earlier.project !== now.project || earlier.environment !== now.environment || earlier.snapshot_digest === now.snapshot_digest || earlier.assessed_at > now.assessed_at)) throw new Denied("profile_conflict");
  const before = new Set(earlier?.findings.map((f) => f.id));
  const worse = (a: Finding, b: Finding): number => ORDER.indexOf(a.severity) - ORDER.indexOf(b.severity) || (a.id < b.id ? -1 : 1);
  const groups = Map.groupBy(now.findings, causeOf);
  return [...groups].map(([cause, all]): Problem => {
    // An accepted finding must not speak for one that nobody accepted.
    const open = all.filter((f) => f.exception.state !== "active");
    const [lead] = (open.length > 0 ? open : all).toSorted(worse) as [Finding];
    return {
      id: digest([now.project, now.environment, cause]), cause, lead, also: all.filter((f) => f !== lead).sort(worse), excepted: open.length === 0,
      certainty: all.some((f) => f.confidence === "high" || before.has(f.id)) ? "confirmed" : "once",
    }; // prettier-ignore
  }).sort((a, b) => Number(a.excepted) - Number(b.excepted) || worse(a.lead, b.lead));
}
