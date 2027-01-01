/** Synthetic contract fixtures for independent review. Case labels support regression testing. */
import { pathToFileURL } from "node:url";
import { References } from "../../identity/profile.ts";
import { digest } from "../../policy/canonical.ts";
import { stamp } from "../../policy/shape.ts";
import { assess } from "../../posture/assess.ts";
import { conclusion, unavailable } from "../../posture/unavailable.ts";
import { expectation, good, type S } from "./posture.cases.ts";
import { NOW, profileOf } from "./world.ts";

type Case = readonly [
  section: "waf" | "access" | "tls",
  name: string,
  expected: ReturnType<typeof conclusion>["state"],
  prepare: (s: S) => void,
];
export const CASES: readonly Case[] = [
  ["waf", "managed-rule-read", "clean", () => {}],
  ["waf", "identical-observations", "clean", (s) => { s.waf.items.push(structuredClone(s.waf.items[2]!)); }],
  ["waf", "complete-inventory-missing-managed-rule", "findings", (s) => { s.waf.items.pop(); }],
  ["waf", "known-log-only-on-partial-list", "findings", (s) => {
    s.waf.coverage = "partial";
    s.waf.items[2]!.log_only = true;
  }],
  ["waf", "partial-list-with-no-visible-problem", "not_established", (s) => { s.waf.coverage = "partial"; }],
  ["waf", "conflicting-enabled-settings", "not_established", (s) => {
    s.waf.items.push({ ...s.waf.items[2]!, enabled: false });
  }],
  ["waf", "conflicting-log-only-settings", "not_established", (s) => {
    s.waf.items.push({ ...s.waf.items[2]!, log_only: true });
  }],
  ["access", "complete-group-policy", "clean", () => {}],
  ["access", "explicit-deny-all", "clean", (s) => {
    s.access.items[0]!.policies = [{ order: 1, decision: "deny", include: ["everyone"], require_mfa: false }];
  }],
  ["access", "observed-broad-allow", "findings", (s) => { s.access.items[0]!.policies[0]!.include = ["everyone"]; }],
  ["access", "observed-excessive-session-on-partial-list", "findings", (s) => {
    s.access.coverage = "partial";
    s.access.items[0]!.session_hours = 48;
  }],
  ["access", "policies-absent-from-observed-application", "not_established", (s) => { s.access.items[0]!.policies = []; }],
  ["access", "application-list-not-read", "not_established", (s) => { s.access = { items: [], coverage: "denied" }; }],
  ["access", "conflicting-policy-views-for-one-application", "not_established", (s) => {
    const different = structuredClone(s.access.items[0]!);
    different.policies[0]!.include = ["everyone"];
    s.access.items.push(different);
  }],
  ["tls", "complete-minimum-and-certificate", "clean", () => {}],
  ["tls", "explicit-higher-minimum", "clean", (s) => { s.tls.items[0]!.min_version = "1.3"; }],
  ["tls", "confirmed-weak-minimum", "findings", (s) => { s.tls.items[0]!.min_version = "1.0"; }],
  ["tls", "confirmed-weak-mode-on-partial-list", "findings", (s) => {
    s.tls.coverage = "partial";
    s.tls.items[0]!.mode = "flexible";
  }],
  ["tls", "assigned-zone-missing", "not_established", (s) => { s.tls.items = []; }],
  ["tls", "observed-zone-with-certificate-visibility-gap", "not_established", (s) => {
    s.tls.items[0]!.certificate_days = null;
  }],
  ["tls", "denied-zone-reading", "not_established", (s) => { s.tls = { items: [], coverage: "denied" }; }],
];

const profile = profileOf("demo-gefi");
const references = new References(Buffer.alloc(32, 7));
const refs = Object.fromEntries(references.all(profile).map((t) => [t.type === "scope" ? t.alias : t.resource.alias, t.ref]));

export function evaluateSecurityPosture(cases = CASES) {
  return cases.map(([section, name, expected, prepare]) => {
    const sections = good(refs);
    prepare(sections);
    const snapshot = { contract: "gefi.cloudflare.posture-snapshot.v2" as const, project: profile.project,
      environment: profile.environment, profile_digest: digest(profile), taken_at: stamp(NOW), sections };
    const policy = expectation(refs);
    const started = performance.now();
    const assessment = assess(profile, references, snapshot, policy, NOW);
    const actual = conclusion(assessment, unavailable(snapshot)).state;
    return { section, name, expected, actual, wall_ms: performance.now() - started,
      coverage: assessment.coverage.sections[section], observed_rules: assessment.judgments
        .filter((j) => j.section === section && j.state === "not_assessed").map((j) => j.rule),
      findings: assessment.findings.map(({ rule, subject, resource }) => ({ rule, subject, resource })) };
  });
}
type Rows = ReturnType<typeof evaluateSecurityPosture>;

function scores(rows: Rows) {
  const unknown = rows.filter((row) => row.expected === "not_established");
  const noFinding = rows.filter((row) => row.expected !== "findings");
  const mustNotBeClean = rows.filter((row) => row.expected !== "clean");
  return {
    cases: rows.length, correct: rows.filter(({ actual, expected }) => actual === expected).length,
    false_positive: [noFinding.filter((row) => row.actual === "findings").length, noFinding.length],
    false_clean: [mustNotBeClean.filter((row) => row.actual === "clean").length, mustNotBeClean.length],
    unknown_covered: [unknown.filter((row) => row.actual === "not_established").length, unknown.length],
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const rows = evaluateSecurityPosture();
  const timed = Array.from({ length: 10 }, () => evaluateSecurityPosture())
    .flat().map(({ wall_ms }) => wall_ms).sort((a, b) => a - b);
  const percentile = (fraction: number) => Number(timed[Math.ceil(timed.length * fraction) - 1]!.toFixed(3));
  console.log(JSON.stringify({ integration: "mock", human_review: "not_run", labels: "regression_fixtures", runtime: process.version,
    overall: scores(rows), sections: Object.fromEntries(["waf", "access", "tls"].map((section) => [section, scores(rows.filter((row) => row.section === section))])),
    timing_ms: { samples: timed.length, p50: percentile(0.5), p95: percentile(0.95) }, rows }, null, 2));
}
