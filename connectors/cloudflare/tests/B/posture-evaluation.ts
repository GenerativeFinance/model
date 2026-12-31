import { pathToFileURL } from "node:url";
/** Public synthetic cases. The six rule families are authored fixtures, not independently sampled labels. */
import { References } from "../../identity/profile.ts";
import { digest } from "../../policy/canonical.ts";
import { stamp } from "../../policy/shape.ts";
import { assess } from "../../posture/assess.ts";
import { SNAPSHOT } from "../../posture/model.ts";
import { conclusion, unavailable } from "../../posture/unavailable.ts";
import { expectation, good, type S, TOKEN } from "./posture.cases.ts";
import { NOW, profileOf } from "./world.ts";

type Category = "finding" | "clean" | "unknown";
type Edit = (sections: S, variant: number) => void;
interface Family {
  readonly name: string;
  readonly finding: readonly [rule: string, subject: string, resource: string | null];
  readonly edits: Readonly<Record<Category, Edit>>;
}

const profile = profileOf("demo-gefi");
const refs = new References(Buffer.alloc(32, 71));
const handles = Object.fromEntries(refs.all(profile).map((t) => [t.type === "scope" ? t.alias : t.resource.alias, t.ref]));
const policy = expectation(handles);
const profileDigest = digest(profile);
const FAMILIES: readonly Family[] = [
  {
    name: "tls",
    finding: ["tls-policy", "min-version", handles["zone-a"]!],
    edits: {
      finding: (s, i) => { s.tls.items[0]!.min_version = i % 2 === 0 ? "1.0" : "1.1"; },
      clean: (s, i) => { s.tls.items[0]!.min_version = i % 2 === 0 ? "1.2" : "1.3"; },
      unknown: (s, i) => { if (i % 2 === 0) s.tls.items.length = 0; else s.tls.items[0]!.min_version = null; },
    },
  },
  {
    name: "access",
    finding: ["access-policy", "admin.example.com#everyone", handles["app-a"]!],
    edits: {
      finding: (s, i) => { s.access.items[0]!.policies[0]!.include = [i % 2 === 0 ? "everyone" : "any_email"]; },
      clean: (s, i) => { s.access.items[0]!.session_hours = 1 + i; },
      unknown: (s, i) => {
        if (i % 2 === 0) s.access.items[0]!.policies.push({ ...s.access.items[0]!.policies[0]!, include: ["email"] });
        else s.access.items[0]!.policies[0]!.require_mfa = null;
      },
    },
  },
  {
    name: "waf",
    finding: ["waf-coverage", "app.example.com#managed", null],
    edits: {
      finding: (s, i) => { if (i % 2 === 0) s.waf.items.pop(); else s.waf.items[2]!.enabled = false; },
      clean: (s, i) => { s.waf.items[2]!.hosts = i % 2 === 0 ? ["app.example.com"] : ["*.example.com"]; },
      unknown: (s, i) => { if (i % 2 === 0) s.waf.items[2]!.hosts = null; else s.waf.coverage = "partial"; },
    },
  },
  {
    name: "token expiry",
    finding: ["token-privilege", `${TOKEN}#expiry`, null],
    edits: {
      finding: (s, i) => { s.tokens.items[0]!.expires_at = stamp(NOW - i * 60); },
      clean: (s, i) => { s.tokens.items[0]!.expires_at = stamp(NOW + 900 + i * 60); },
      unknown: (s, i) => { if (i % 2 === 0) s.tokens.items[0]!.outside = null; else s.tokens = { coverage: "denied", items: [] }; },
    },
  },
  {
    name: "worker exposure",
    finding: ["worker-bindings", "preview_urls#public", handles["worker-a"]!],
    edits: {
      finding: (s) => { s.workers.items[0]!.preview_urls = true; },
      clean: (s) => { s.workers.items[0]!.preview_urls = false; },
      unknown: (s, i) => { if (i % 2 === 0) s.workers.items[0]!.preview_urls = null; else s.workers.items.length = 0; },
    },
  },
  {
    name: "origin metadata",
    finding: ["dns-origin-leak", "mail.example.com#A", handles["dns-a"]!],
    edits: {
      finding: (s) => { s.dns.items.push({ ...s.dns.items[1]!, name: "mail.example.com", proxied: false }); },
      clean: (s, i) => { s.dns.items.push({ ...s.dns.items[1]!, name: "mail.example.com", proxied: false, origin: `org_${String(i + 9).padStart(40, "0")}` }); },
      unknown: (s, i) => { if (i % 2 === 0) s.dns.items[1]!.proxied = null; else s.tls.items[0]!.dns_only_enforced = null; },
    },
  },
];

const CATEGORIES: readonly Category[] = ["finding", "clean", "unknown"];

export function runPostureEvaluation() {
  const counts = { finding: 0, clean: 0, unknown: 0 };
  const expected = { finding: 0, clean: 0, unknown: 0 };
  const mismatches: { family: string; variant: number; expected: string; actual: string }[] = [];
  const times: number[] = [];
  let falsePositive = 0;
  let falseClean = 0;
  let bytes = 0;
  let exactFinding = 0;
  for (const family of FAMILIES) for (const category of CATEGORIES) for (let variant = 0; variant < 10; variant += 1) {
    const sections = good(handles);
    family.edits[category](sections, variant);
    const input = {
      contract: "gefi.cloudflare.posture-snapshot.v2", project: profile.project, environment: profile.environment,
      profile_digest: profileDigest, taken_at: stamp(NOW - variant * 60), sections,
    };
    const start = performance.now();
    const { assessment, verdict } = (() => {
      try {
        const assessment = assess(profile, refs, input, policy, NOW);
        return { assessment, verdict: conclusion(assessment, unavailable(SNAPSHOT(input))) };
      } catch (error) {
        throw new Error(`${family.name} ${category} ${variant}: fixture could not be assessed`, { cause: error });
      }
    })();
    times.push(performance.now() - start);
    bytes += Buffer.byteLength(JSON.stringify({ assessment, verdict }));
    const actual = verdict.state === "findings" ? "finding" : verdict.state === "not_established" ? "unknown" : "clean";
    expected[category] += 1;
    counts[actual] += 1;
    const f = assessment.findings[0];
    const matched = assessment.findings.length === 1 && f !== undefined && f.rule === family.finding[0] &&
      f.subject === family.finding[1] && f.resource === family.finding[2] && f.evidence.length > 0;
    if (category === "finding" && matched) exactFinding += 1;
    if (actual === "finding" && category !== "finding") falsePositive += 1;
    if (actual === "clean" && category !== "clean") falseClean += 1;
    if (actual !== category || (category === "finding" && !matched)) mismatches.push({ family: family.name, variant, expected: category, actual });
  }
  times.sort((a, b) => a - b);
  const p = (percentile: number) => Number(times[Math.ceil(percentile * times.length) - 1]!.toFixed(3));
  return { integration: "mock", labels: "author_fixtures", families: FAMILIES.length, expected, counts, exactFinding,
    falsePositive, falseClean, mismatches, outputBytes: bytes, p50Ms: p(0.5), p95Ms: p(0.95) };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  console.log(JSON.stringify(runPostureEvaluation(), null, 2));
}
