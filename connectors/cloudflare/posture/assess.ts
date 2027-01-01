/** Runs the rules, compares two results and proposes what to do. Nothing here can change or contact anything. */
import { digest, type Json } from "../policy/canonical.ts";
import { type Profile, References } from "../identity/profile.ts";
import { Denied } from "../policy/reasons.ts";
import { seconds, stamp } from "../policy/shape.ts";
import { COVERAGE, type Coverage, EXPECTED, type Expected, type Section, SECTIONS, SNAPSHOT, type Snapshot } from "./model.ts";
import { hasUniquePolicyOrders, type Rule, RULESET, type Severity, type Verdict } from "./rules.ts";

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
  /** What the finding rests on: digests of the observed items, so that a person can find them in the snapshot. */
  readonly evidence: readonly { readonly section: Section; readonly items_digest: string; readonly snapshot_digest: string; readonly taken_at: string }[];
  readonly owner: string;
  readonly exception: { readonly state: "none" | "active" | "expired"; readonly expires_at: string | null };
  readonly remediation: { readonly proposal: string; readonly prerequisites: readonly string[]; readonly requires: "human_approval"; readonly proposal_digest: string };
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
  /** Finding identities affirmatively checked and observed to pass. Older records lack this evidence. */
  readonly passed?: readonly string[];
}
export interface Assessment {
  readonly contract: "gefi.cloudflare.posture-assessment.v2";
  readonly project: string;
  readonly environment: string;
  readonly snapshot_digest: string;
  readonly policy_digest: string;
  readonly profile_digest?: string;
  readonly assessed_at: string;
  readonly expires_at: string;
  /** How much of the rule set could be answered at all. Few findings with little coverage are not good news. */
  readonly coverage: { readonly rules: number; readonly assessed: number; readonly sections: Readonly<Record<Section, Coverage>> };
  readonly judgments: readonly Judgment[];
  readonly findings: readonly Finding[];
}

/** These sections may name a scoped parent when the inventory cannot expose an exact child reference. */
const kindsBySection: Partial<Record<Section, readonly string[]>> = {
  dns: ["dns_record", "zone"],
  tls: ["zone"],
  waf: ["ruleset", "account", "zone"],
  access: ["access_app", "account"],
  api_shield: ["api_shield", "zone"],
  workers: ["worker"],
  environments: ["worker"],
};

function observedCoverage(snapshot: Snapshot, expected: Expected, kinds: ReadonlyMap<string, string>, zones: readonly string[]): Record<Section, Coverage> {
  const coverage = Object.fromEntries(SECTIONS.map((section) => [section, snapshot.sections[section].coverage])) as Record<Section, Coverage>;
  const checked = (ref: string, allowed: readonly string[]) => {
    if (!allowed.includes(kinds.get(ref) ?? "")) throw new Denied("resource_unknown");
  };
  for (const section of SECTIONS) {
    const allowed = kindsBySection[section];
    if (!allowed) continue;
    for (const item of snapshot.sections[section].items) checked(item.ref, allowed);
  }
  for (const item of snapshot.sections.storage.items) checked(item.ref, [item.kind]);
  for (const item of expected.bindings) checked(item.worker, ["worker"]);
  for (const ref of expected.public_buckets) checked(ref, ["r2"]);

  const remaining = (section: "tls" | "workers" | "storage", required: readonly string[]) => {
    if (coverage[section] !== "complete") return;
    const seen = new Set(snapshot.sections[section].items.map((item) => item.ref));
    if (required.some((ref) => !seen.has(ref))) coverage[section] = "partial";
  };
  const seenTls = new Map<string, Snapshot["sections"]["tls"]["items"][number]>();
  for (const item of snapshot.sections.tls.items) {
    const earlier = seenTls.get(item.ref);
    if (earlier && digest(earlier) !== digest(item)) throw new Denied("document_malformed");
    seenTls.set(item.ref, item);
  }
  remaining("tls", zones);
  remaining("workers", expected.bindings.map((item) => item.worker));
  remaining("storage", expected.public_buckets);
  if (coverage.access === "complete" && snapshot.sections.access.items.some((app) =>
    !hasUniquePolicyOrders(app.policies))) coverage.access = "partial";
  return coverage;
}

/** An ambiguous slot cannot support a finding or a pass. Evidence digests still cover every original row. */
function consistentRows<T>(items: readonly T[], keyOf: (item: T) => string): { items: readonly T[]; conflicted: boolean } {
  const first = new Map<string, T>();
  const conflicts = new Set<string>();
  for (const item of items) {
    const key = keyOf(item);
    const previous = first.get(key);
    if (previous === undefined) first.set(key, item);
    else if (!conflicts.has(key) && digest(previous) !== digest(item)) conflicts.add(key);
  }
  return { items: conflicts.size ? items.filter((item) => !conflicts.has(keyOf(item))) : items, conflicted: conflicts.size > 0 };
}

export function assess(profile: Profile, references: References, rawSnapshot: unknown, rawExpected: unknown, now: number): Assessment {
  const snapshot: Snapshot = SNAPSHOT(rawSnapshot);
  const expected: Expected = EXPECTED(rawExpected);
  if (snapshot.project !== profile.project || snapshot.environment !== profile.environment || snapshot.profile_digest !== digest(profile)) throw new Denied("profile_conflict");
  const expires = seconds(snapshot.taken_at) + expected.max_age_hours * 3600;
  if (now < seconds(snapshot.taken_at) || now >= expires) throw new Denied("snapshot_stale");
  // Every reference in the input must belong to this project, or the check itself would leak across projects.
  const targets = references.all(profile);
  const kinds = new Map(targets.map((t): [string, string] => [t.ref, t.kind]));
  const refs = [...JSON.stringify([rawSnapshot, rawExpected]).matchAll(/ref_[0-9a-f]{40}/g)].map((m) => m[0]);
  if (refs.some((ref) => !kinds.has(ref))) throw new Denied("resource_unknown");
  if (expected.residency !== null && profile.residency !== "global" && expected.residency !== profile.residency) throw new Denied("profile_conflict");

  const sections = observedCoverage(snapshot, expected, kinds, targets.filter((t) => t.type === "scope" && t.kind === "zone").map((t) => t.ref));
  const waf = consistentRows(snapshot.sections.waf.items, (r) => `${r.ref} ${r.level} ${r.phase} ${r.order}`);
  const access = consistentRows(snapshot.sections.access.items, (app) => `${app.ref} ${app.host}`);
  if (waf.conflicted && sections.waf === "complete") sections.waf = "partial";
  if (access.conflicted && sections.access === "complete") sections.access = "partial";
  const judgments: Judgment[] = [];
  const findings: Finding[] = [];
  const context = { expected, snapshot, environment: profile.environment, now, kinds };
  const snapshot_digest = digest(snapshot);
  const policy_digest = digest(expected);
  const digests = new Map<string, string>();
  const bySection = new Map<Section, Map<string, { readonly ref: string }[]>>();
  const evidence = (section: Section, ref: string | null) => {
    const key = `${section} ${ref ?? "*"}`;
    let items_digest = digests.get(key);
    if (items_digest === undefined) {
      const { items } = snapshot.sections[section];
      let mine: readonly { readonly ref: string }[] = items;
      if (ref !== null) {
        let grouped = bySection.get(section);
        if (!grouped) bySection.set(section, (grouped = Map.groupBy(items as readonly { readonly ref: string }[], (i) => i.ref)));
        mine = grouped.get(ref) ?? [];
      }
      digests.set(key, (items_digest = digest(mine as unknown as Json)));
    }
    return { section, items_digest, snapshot_digest, taken_at: snapshot.taken_at };
  };
  for (const rule of RULESET) {
    const items = rule.section === "waf" ? waf.items : rule.section === "access" ? access.items : snapshot.sections[rule.section].items;
    const uses = rule.uses ?? [];
    // The least that any of its sections gives.
    const coverage = COVERAGE[Math.max(...[rule.section, ...uses].map((s) => COVERAGE.indexOf(sections[s])))]!;
    const readable = coverage === "complete" || coverage === "partial";
    const complete = coverage === "complete";
    // Items of a section that was not read are ignored: they cannot be trusted to be what they claim.
    const verdicts = readable ? [...rule.check(items, context), ...(complete && rule.missing ? rule.missing(items, context) : [])] : [];
    // Two records of one name and type give the same finding twice. One that observed something else is kept.
    const failed = [...new Map(verdicts.filter((v) => v.state === "fail").map((v) => [digest([v.ref, v.subject, v.observed]), v])).values()];
    const unknown = verdicts.filter((v) => v.state === "unknown");
    const live = failed.map((v) => ({ ...finding(rule, v, coverage, expected, profile, now,
      { snapshot_digest, policy_digest, profile_digest: snapshot.profile_digest }), evidence: [evidence(rule.section, v.ref), ...uses.map((s) => evidence(s, null))] }));
    findings.push(...live);
    const open = live.filter((f) => f.exception.state !== "active");
    const passed = complete ? [...new Set(verdicts.filter((v) => v.state === "ok").map((v) => findingId(profile, rule, v)))].sort() : [];
    judgments.push({
      rule: rule.id, rule_version: rule.version, section: rule.section, coverage, checked: verdicts.length,
      state: open.length > 0 ? "fail" : !complete || unknown.length > 0 ? "not_assessed" : live.length > 0 ? "excepted" : "pass",
      unknown: readable ? [...unknown.map((v) => `${v.ref ?? "-"} ${v.subject}`), ...(!complete ? ["section"] : [])].sort() : ["section"],
      ...(passed.length && { passed }),
    }); // prettier-ignore
  }
  findings.sort((a, b) => (a.id < b.id ? -1 : 1));
  return {
    contract: "gefi.cloudflare.posture-assessment.v2", project: profile.project, environment: profile.environment, snapshot_digest, policy_digest, profile_digest: snapshot.profile_digest,
    assessed_at: stamp(now), expires_at: stamp(expires),
    coverage: { rules: judgments.length, assessed: judgments.filter((j) => j.state !== "not_assessed").length, sections }, judgments, findings,
  }; // prettier-ignore
}

function findingId(profile: Profile, rule: Rule, v: Verdict): string {
  return digest({ project: profile.project, environment: profile.environment, rule: rule.id, ref: v.ref, subject: v.subject });
}

function finding(rule: Rule, v: Verdict, coverage: Coverage, expected: Expected, profile: Profile, now: number,
  basis: { snapshot_digest: string; policy_digest: string; profile_digest: string }): Omit<Finding, "evidence"> {
  const id = findingId(profile, rule, v);
  const allowed = expected.exceptions.filter((e) => e.rule === rule.id && e.ref === v.ref && e.subject === v.subject && profile.reviewers.includes(e.approved_by));
  const active = allowed.find((e) => seconds(e.expires_at) > now);
  const latest = active ?? allowed.at(-1);
  const proposal = { ...basis, finding: id, rule: rule.id, rule_version: rule.version, resource: v.ref, subject: v.subject, observed: v.observed, expected: v.expected, action: v.fix, prerequisites: rule.needs };
  return {
    id, rule: rule.id, rule_version: rule.version, resource: v.ref, subject: v.subject, observed: v.observed, expected: v.expected, severity: v.severity,
    confidence: v.confidence, coverage, owner: expected.owner,
    exception: { state: active ? "active" : latest ? "expired" : "none", expires_at: latest?.expires_at ?? null },
    // A proposal is not a plan. A change still needs a plan, a recorded state and an approval by a person at the gate.
    remediation: { proposal: v.fix, prerequisites: rule.needs, requires: "human_approval", proposal_digest: digest(proposal) },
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
  if (earlier.project !== later.project || earlier.environment !== later.environment || later.assessed_at < earlier.assessed_at ||
      (earlier.profile_digest !== undefined && later.profile_digest !== undefined && earlier.profile_digest !== later.profile_digest)) throw new Denied("profile_conflict");
  const was = new Map(earlier.findings.map((f) => [f.id, f]));
  const is = new Set(later.findings.map((f) => f.id));
  const judgments = new Map(later.judgments.map((j) => [j.rule, { ...j, passed: new Set(j.passed) }]));
  const out = new Map<string, Change>();
  for (const id of is) out.set(id, was.has(id) ? "persisting" : history.has(id) ? "reopened" : "new");
  for (const [id, f] of was) {
    if (is.has(id)) continue;
    const j = judgments.get(f.rule);
    const comparable = j !== undefined && j.rule_version === f.rule_version && j.coverage === "complete" && j.unknown.length === 0 && j.passed.has(id)
      && later.policy_digest === earlier.policy_digest && earlier.profile_digest !== undefined && later.profile_digest === earlier.profile_digest
      && later.snapshot_digest !== earlier.snapshot_digest;
    out.set(id, comparable ? "fixed" : "unverified");
  }
  return out;
}

/** An assessment that is too old says nothing about today. */
export const isCurrent = (a: Assessment, now: number): boolean => now >= seconds(a.assessed_at) && now < seconds(a.expires_at);
