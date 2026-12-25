/** Runs the rules, compares two results and proposes what to do. Nothing here can change or contact anything. */
import { digest, type Json } from "../policy/canonical.ts";
import { type Profile, References } from "../identity/profile.ts";
import { Denied } from "../policy/reasons.ts";
import { seconds, stamp } from "../policy/shape.ts";
import { type Coverage, EXPECTED, type Expected, SNAPSHOT, type Snapshot } from "./model.ts";
import { type Rule, RULESET, type Severity, type Verdict } from "./rules.ts";

export interface Finding {
  readonly id: string;
  readonly rule: string;
  readonly rule_version: number;
  readonly resource: string | null;
  readonly subject: string;
  readonly observed: Json;
  readonly expected: string;
  readonly severity: Severity;
  readonly confidence: "high" | "medium";
  readonly coverage: Coverage;
  readonly owner: string;
  readonly exception: { readonly state: "none" | "active" | "expired"; readonly expires_at: string | null };
  readonly remediation: { readonly proposal: string; readonly requires: "human_approval"; readonly proposal_digest: string };
  readonly verification: readonly string[];
}
export interface Judgment {
  readonly rule: string;
  readonly rule_version: number;
  readonly section: string;
  readonly coverage: Coverage;
  /**
   * `pass` needs a completely read section in which every item could be judged. `excepted`: it fails, and a person
   * accepted that for a limited time.
   */
  readonly state: "pass" | "fail" | "excepted" | "not_assessed";
  readonly checked: number;
  readonly unknown: readonly string[];
}
export interface Assessment {
  readonly contract: "gefi.cloudflare.posture-assessment.v1";
  readonly project: string;
  readonly environment: string;
  readonly snapshot_digest: string;
  readonly policy_digest: string;
  readonly assessed_at: string;
  readonly expires_at: string;
  readonly judgments: readonly Judgment[];
  readonly findings: readonly Finding[];
}

export function assess(profile: Profile, references: References, rawSnapshot: unknown, rawExpected: unknown, now: number): Assessment {
  const snapshot: Snapshot = SNAPSHOT(rawSnapshot);
  const expected: Expected = EXPECTED(rawExpected);
  if (snapshot.project !== profile.project || snapshot.environment !== profile.environment || snapshot.profile_digest !== digest(profile)) throw new Denied("profile_conflict");
  const expires = seconds(snapshot.taken_at) + expected.max_age_hours * 3600;
  if (now < seconds(snapshot.taken_at) || now >= expires) throw new Denied("snapshot_stale");
  // Every reference in the input must belong to this project, or the check itself would leak across projects.
  const owned = new Set(references.all(profile).map((t) => t.ref));
  const refs = [...JSON.stringify([rawSnapshot, rawExpected]).matchAll(/ref_[0-9a-f]{40}/g)].map((m) => m[0]);
  if (refs.some((ref) => !owned.has(ref))) throw new Denied("resource_unknown");
  if (expected.residency !== null && profile.residency !== "global" && expected.residency !== profile.residency) throw new Denied("profile_conflict");

  const judgments: Judgment[] = [];
  const findings: Finding[] = [];
  const context = { expected, snapshot, environment: profile.environment, now };
  for (const rule of RULESET) {
    const { coverage, items } = snapshot.sections[rule.section];
    const readable = coverage === "complete" || coverage === "partial";
    const complete = coverage === "complete";
    // Items of a section that was not read are ignored: they cannot be trusted to be what they claim.
    const verdicts = readable ? [...rule.check(items, context), ...(complete && rule.missing ? rule.missing(items, context) : [])] : [];
    const failed = verdicts.filter((v) => v.state === "fail");
    const unknown = verdicts.filter((v) => v.state === "unknown");
    const live = failed.map((v) => finding(rule, v, coverage, expected, profile, now));
    findings.push(...live);
    const open = live.filter((f) => f.exception.state !== "active");
    judgments.push({
      rule: rule.id, rule_version: rule.version, section: rule.section, coverage, checked: verdicts.length,
      state: open.length > 0 ? "fail" : !complete || unknown.length > 0 ? "not_assessed" : live.length > 0 ? "excepted" : "pass",
      unknown: readable ? unknown.map((v) => `${v.ref ?? "-"} ${v.subject}`).sort() : ["section"],
    }); // prettier-ignore
  }
  findings.sort((a, b) => (a.id < b.id ? -1 : 1));
  return {
    contract: "gefi.cloudflare.posture-assessment.v1", project: profile.project, environment: profile.environment, snapshot_digest: digest(snapshot), policy_digest: digest(expected),
    assessed_at: stamp(now), expires_at: stamp(expires), judgments, findings,
  }; // prettier-ignore
}

function finding(rule: Rule, v: Verdict, coverage: Coverage, expected: Expected, profile: Profile, now: number): Finding {
  const id = digest({ project: profile.project, environment: profile.environment, rule: rule.id, ref: v.ref, subject: v.subject });
  const allowed = expected.exceptions.filter((e) => e.rule === rule.id && e.subject === v.subject);
  const active = allowed.find((e) => seconds(e.expires_at) > now);
  const latest = active ?? allowed.at(-1);
  const proposal = { finding: id, rule: rule.id, rule_version: rule.version, resource: v.ref, subject: v.subject, observed: v.observed, action: v.fix };
  return {
    id, rule: rule.id, rule_version: rule.version, resource: v.ref, subject: v.subject, observed: v.observed, expected: v.expected, severity: v.severity,
    confidence: v.confidence, coverage, owner: expected.owner,
    exception: { state: active ? "active" : latest ? "expired" : "none", expires_at: latest?.expires_at ?? null },
    // A proposal is not a plan. A change still needs a plan, a recorded state and an approval by a person at the gate.
    remediation: { proposal: v.fix, requires: "human_approval", proposal_digest: digest(proposal) },
    verification: [v.verify, `Run ${rule.id} version ${rule.version} again on a new, completely read snapshot. It must pass.`],
  }; // prettier-ignore
}

export type Change = "new" | "persisting" | "fixed" | "reopened" | "unverified";

/**
 * Compare findings by their identity. `history` holds the ids that were fixed at some earlier time.
 *
 * A finding counts as fixed only when the same version of its rule could judge everything in a complete section.
 * Otherwise its absence means nothing, and it stays `unverified`.
 */
export function compare(earlier: Assessment, later: Assessment, history: ReadonlySet<string> = new Set()): ReadonlyMap<string, Change> {
  if (earlier.project !== later.project || earlier.environment !== later.environment || later.assessed_at < earlier.assessed_at) throw new Denied("profile_conflict");
  const was = new Map(earlier.findings.map((f) => [f.id, f]));
  const is = new Set(later.findings.map((f) => f.id));
  const out = new Map<string, Change>();
  for (const id of is) out.set(id, was.has(id) ? "persisting" : history.has(id) ? "reopened" : "new");
  for (const [id, f] of was) {
    if (is.has(id)) continue;
    const j = later.judgments.find((x) => x.rule === f.rule);
    const comparable = j !== undefined && j.rule_version === f.rule_version && j.coverage === "complete" && j.unknown.length === 0 && later.policy_digest === earlier.policy_digest;
    out.set(id, comparable ? "fixed" : "unverified");
  }
  return out;
}

/** An assessment that is too old says nothing about today. */
export const isCurrent = (a: Assessment, now: number): boolean => now >= seconds(a.assessed_at) && now < seconds(a.expires_at);
