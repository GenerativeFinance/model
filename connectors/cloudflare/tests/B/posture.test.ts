import assert from "node:assert/strict";
import { test } from "node:test";
import { type Assessment, assess, compare, isCurrent } from "../../posture/assess.ts";
import { covers, RULESET } from "../../posture/rules.ts";
import { References } from "../../identity/profile.ts";
import { digest } from "../../policy/canonical.ts";
import { stamp } from "../../policy/shape.ts";
import { randomBytes } from "node:crypto";
import { type E, expectation, good, NEGATIVE, POSITIVE, type Refs, type S, TOKEN } from "./posture.cases.ts";
import { NOW, profileOf } from "./world.ts";

const profile = profileOf("demo-gefi");
const references = new References(randomBytes(32));
const refs: Refs = Object.fromEntries(references.all(profile).map((t) => [t.type === "scope" ? t.alias : t.resource.alias, t.ref]));

function run(edit: (s: S, e: E, r: Refs) => void = () => {}, now = NOW, taken = NOW): Assessment {
  const [sections, expected] = [good(refs), expectation(refs)];
  edit(sections, expected, refs);
  return assess(profile, references, { contract: "gefi.cloudflare.posture-snapshot.v2", project: "demo-gefi", environment: "dev", profile_digest: digest(profile), taken_at: stamp(taken), sections }, expected, now);
}
const names = (a: Assessment): string[] => a.findings.map((f) => `${f.rule} ${f.subject}`).sort();
const judged = (a: Assessment, rule: string) => a.judgments.find((j) => j.rule === rule)!;

test("labelled configurations: recall and false positives", (t) => {
  let [found, wanted, extra] = [0, 0, 0];
  const wrong: string[] = [];
  for (const [name, edit, expected = []] of [...POSITIVE, ...NEGATIVE]) {
    const got = names(run(edit));
    found += expected.filter((x) => got.includes(x)).length;
    wanted += expected.length;
    extra += got.filter((x) => !expected.includes(x)).length;
    if (got.join() !== [...expected].sort().join()) wrong.push(`${name}: ${got.join(", ")}`);
  }
  const falsePositives = NEGATIVE.filter(([, edit]) => run(edit).findings.length > 0).length;
  t.diagnostic(`positive=${POSITIVE.length} negative=${NEGATIVE.length} findings=${wanted} recall=${found}/${wanted} extra=${extra} negative_cases_with_findings=${falsePositives} labels=author independent_labels=not_run`);
  assert.deepEqual(wrong, []);
  assert.ok(POSITIVE.length >= 50 && NEGATIVE.length >= 50);
  const covered = new Set(POSITIVE.flatMap(([, , e = []]) => e.map((x) => x.split(" ")[0])));
  assert.deepEqual(RULESET.map((r) => r.id).filter((id) => !covered.has(id)), [], "every rule has a positive case");
});

test("every finding is complete, and the same input gives the same result", () => {
  const a = run((s) => void (s.dns.items[0]!.proxied = false));
  const f = a.findings.find((x) => x.rule === "dns-exposure");
  assert.equal(f!.resource, refs["dns-a"]);
  assert.deepEqual(f!.observed, { name: "app.example.com", type: "CNAME", proxied: false });
  assert.deepEqual([f!.severity, f!.confidence, f!.coverage, f!.owner, f!.remediation.requires], ["high", "high", "complete", "demo-owner", "human_approval"]);
  assert.ok(f!.expected && f!.remediation.proposal && f!.verification.length === 2);
  assert.match(f!.remediation.proposal_digest, /^[0-9a-f]{64}$/);
  assert.ok(a.findings.every((x) => x.remediation.prerequisites.length > 0 && x.evidence.length > 0));
  // The evidence can be found again in the snapshot, and it is another one when the items differ.
  const items = good(refs).dns.items.map((r, i) => (i === 0 ? { ...r, proxied: false } : r));
  assert.deepEqual(f!.evidence.map((e) => [e.section, e.items_digest, e.snapshot_digest]), [["dns", digest(items), a.snapshot_digest]]);
  assert.deepEqual(a.findings.find((x) => x.rule === "waf-reach")!.evidence.map((e) => e.section), ["dns", "tls"]);
  assert.equal(digest(a), digest(run((s) => void (s.dns.items[0]!.proxied = false))));
  assert.ok(!JSON.stringify(a).includes(profile.account.id));
});

test("every finding of every case names its resource, its evidence and a remedy that a person has to approve", () => {
  const known = new Set(references.all(profile).map((t) => t.ref));
  const severity = new Map<string, Set<string>>();
  let count = 0;
  for (const [name, edit] of POSITIVE) {
    const [sections, expected] = [good(refs), expectation(refs)];
    edit(sections, expected, refs);
    const a = run(edit);
    for (const f of a.findings) {
      const at = `${name}: ${f.rule} ${f.subject}`;
      count++;
      const rule = RULESET.find((r) => r.id === f.rule)!;
      assert.equal(f.id, digest({ project: "demo-gefi", environment: "dev", rule: f.rule, ref: f.resource, subject: f.subject }), at);
      assert.equal(f.rule_version, rule.version, at);
      assert.ok(f.resource === null || known.has(f.resource), at);
      assert.ok(["critical", "high", "medium", "low"].includes(f.severity), at);
      assert.deepEqual(f.evidence.map((e) => e.section), [rule.section, ...(rule.uses ?? [])], at);
      // The digest of the evidence is that of the items in the snapshot. Without a resource it covers the whole section.
      const items = sections[rule.section].items as readonly { ref: string }[];
      assert.equal(f.evidence[0]!.items_digest, digest((f.resource === null ? items : items.filter((i) => i.ref === f.resource)) as never), at);
      assert.ok(f.evidence.every((e) => e.snapshot_digest === a.snapshot_digest && e.taken_at === stamp(NOW)), at);
      assert.ok(f.remediation.requires === "human_approval" && f.remediation.proposal.length > 0 && f.remediation.prerequisites.length > 0 && f.verification.length === 2, at);
      const key = `${f.rule} ${f.subject.replace(TOKEN, "").split("#").at(-1)!.replace(/-\d+$/, "")}`;
      severity.set(key, (severity.get(key) ?? new Set()).add(f.severity));
    }
  }
  assert.ok(count > 80, String(count));
  // Only these depend on how bad the value is.
  assert.deepEqual([...severity].filter(([, s]) => s.size > 1).map(([k]) => k).sort(), ["access-policy bypass", "api-shield unsaved", "tls-policy certificate", "tls-policy mode"]);
});

test("what was not seen is never a pass", () => {
  for (const coverage of ["denied", "unentitled", "absent"] as const) {
    const a = run((s) => void (s.api_shield = { coverage, items: [] }));
    assert.deepEqual([judged(a, "api-shield").state, judged(a, "api-shield").coverage], ["not_assessed", coverage]);
    assert.deepEqual(names(a), [], "a missing entitlement is not reported as a missing operation");
  }
  const partial = run((s) => { s.dns.coverage = "partial"; s.dns.items[0]!.proxied = false; s.access = { coverage: "partial", items: [] }; });
  assert.equal(judged(partial, "dns-exposure").state, "fail", "a fault that was seen is a fault");
  assert.equal(partial.findings[0]!.coverage, "partial");
  assert.equal(judged(partial, "dns-dangling").state, "not_assessed");
  assert.equal(judged(partial, "access-policy").state, "not_assessed");
  assert.ok(!names(partial).some((n) => n.includes("#application")), "an application may be in the unread part");
  assert.equal(partial.coverage.rules, RULESET.length);
  assert.equal(partial.coverage.assessed, partial.judgments.filter((j) => j.state !== "not_assessed").length);
  assert.equal(partial.coverage.sections.dns, "partial");
  // A rule that compares two sections needs both.
  const half = run((s) => void (s.storage = { coverage: "denied", items: [] }));
  assert.deepEqual([judged(half, "binding-residency").state, judged(half, "binding-residency").coverage], ["not_assessed", "denied"]);
  const unknown: [string, (s: S) => void][] = [
    ["dns-origin-leak", (s) => { s.dns.items[1]!.origin = null; s.dns.items.push({ ...s.dns.items[0]!, name: "mail.example.com", proxied: false, origin: `org_${"0".repeat(40)}` }); }],
    ["waf-reach", (s) => void (s.dns.items[0]!.proxied = null)],
    ["tls-policy", (s) => void (s.tls.items[0]!.certificate_days = null)],
    ["tls-policy", (s) => void (s.tls.items[0]!.dns_only_enforced = null)],
    ["storage-cors", (s) => void (s.storage.items[0]!.cors = null)],
    ["token-privilege", (s) => void (s.tokens.items[0]!.outside = null)],
    ["token-privilege", (s) => void (s.tokens.items[0]!.environments = null)],
    ["worker-bindings", (s) => void s.workers.items[0]!.bindings.push({ name: "DB", type: "d1", ref: null, owned: true })],
    ["binding-residency", (s) => { s.storage.items.pop(); s.workers.items[0]!.bindings.push({ name: "DB", type: "d1", ref: refs["d1-a"]!, owned: true }); }],
    ["dns-exposure", (s) => void (s.dns.items[0]!.proxied = null)],
    ["dns-dangling", (s) => void (s.dns.items[0]!.target = "unknown")],
    ["tls-policy", (s) => void (s.tls.items[0]!.min_version = null)],
    ["waf-coverage", (s) => void (s.waf.items[2]!.hosts = null)],
    ["waf-coverage", (s) => void s.waf.items.push({ ...s.waf.items[0]!, order: 2, action: "skip", skips: ["managed"], hosts: null })],
    ["waf-log-only", (s) => void (s.waf.items[2]!.log_only = null)],
    ["access-policy", (s) => void (s.access.items[0]!.session_hours = null)],
    ["api-shield", (s) => void (s.api_shield.items[0]!.auth_action = null)],
    ["worker-bindings", (s) => void (s.workers.items[0]!.workers_dev = null)],
    ["storage-public", (s) => void (s.storage.items[0]!.custom_domains = null)],
    ["regional-isolation", (s) => void (s.storage.items[1]!.jurisdiction = null)],
    ["token-privilege", (s) => void (s.tokens.items[0]!.last_used_days = null)],
    ["dependency-advisory", (s) => void (s.dependencies.items[0]!.version = null)],
  ];
  for (const [rule, edit] of unknown) {
    const a = run(edit);
    assert.equal(judged(a, rule).state, "not_assessed", rule);
    assert.ok(judged(a, rule).unknown.length > 0);
    assert.deepEqual(names(a), []);
  }
  assert.ok(run().judgments.every((j) => j.state === "pass"));
});

test("an exception hides nothing and ends", () => {
  const exception = { rule: "tls-policy", subject: "mode", approved_by: "reviewer-one", reason: "Origin moves in January", expires_at: stamp(NOW + 3600) };
  const edit = (s: S, e: E): void => { s.tls.items[0]!.mode = "full"; e.exceptions = [{ ...exception, ref: s.tls.items[0]!.ref }]; };
  const active = run(edit);
  assert.deepEqual([active.findings[0]!.exception.state, judged(active, "tls-policy").state], ["active", "excepted"]);
  const ended = run(edit, NOW + 3600);
  assert.deepEqual([ended.findings[0]!.exception.state, judged(ended, "tls-policy").state], ["expired", "fail"]);
  const other = run((s, e) => { edit(s, e); s.tls.items[0]!.always_https = false; });
  assert.equal(judged(other, "tls-policy").state, "fail", "it covers one subject only");
  const subject = profileOf("demo-gefi", "dev", (p) => { p.zones = [...p.zones, { alias: "zone-b", id: "8".repeat(32) }]; });
  const second = references.all(subject).find((t) => t.type === "scope" && t.alias === "zone-b")!.ref;
  const sections = good(refs);
  const expected = expectation(refs);
  edit(sections, expected);
  sections.tls.items.push({ ...sections.tls.items[0]!, ref: second });
  const elsewhere = assess(subject, references, { contract: "gefi.cloudflare.posture-snapshot.v2", project: subject.project,
    environment: subject.environment, profile_digest: digest(subject), taken_at: stamp(NOW), sections }, expected, NOW);
  assert.deepEqual(elsewhere.findings.filter((f) => f.rule === "tls-policy" && f.subject === "mode").map((f) => f.exception.state).sort(), ["active", "none"], "it covers one resource only");
  assert.equal(judged(elsewhere, "tls-policy").state, "fail");
});

test("before and after: fixed, back again, or not verified", () => {
  const bad = (s: S): void => void (s.dns.items[0]!.proxied = false);
  const before = run(bad);
  const id = before.findings.find((f) => f.rule === "dns-exposure")!.id;
  const later = (edit?: (s: S, e: E) => void) => run(edit, NOW + 600, NOW + 600);
  assert.equal(compare(before, later()).get(id), "fixed");
  assert.equal(compare(before, before).get(id), "persisting", "two assessments of the same second");
  assert.equal(compare(before, later(bad)).get(id), "persisting");
  assert.equal(compare(later(), run(bad, NOW + 900, NOW + 900), new Set([id])).get(id), "reopened");
  assert.equal(compare(later(), run(bad, NOW + 900, NOW + 900)).get(id), "new");
  for (const edit of [
    (s: S) => void s.dns.items.shift(),
    (s: S) => void (s.dns = { coverage: "denied", items: [] }),
    (s: S) => void (s.dns.coverage = "partial"),
    (s: S) => void (s.dns.items[0]!.proxied = null),
    (_s: S, e: E) => void e.dns_only.push("app.example.com"), // The rule was changed, not the record.
  ]) assert.equal(compare(before, later(edit)).get(id), "unverified");
  assert.throws(() => compare(later(), before), { code: "profile_conflict" });
  for (const other of [{ project: "demo-two" }, { environment: "prod" as const }]) assert.throws(() => compare(before, { ...later(), ...other }), { code: "profile_conflict" }, "two projects are not compared");
});

test("a later observation binds the remediation proposal to its own evidence", () => {
  const risk = (s: S): void => void (s.tls.items[0]!.mode = "flexible");
  const first = run(risk).findings[0]!;
  const second = run(risk, NOW + 60, NOW + 60).findings[0]!;
  assert.equal(first.id, second.id);
  assert.notEqual(first.remediation.proposal_digest, second.remediation.proposal_digest);
});

test("old, foreign and malformed input is refused", () => {
  assert.throws(() => run(undefined, NOW + 24 * 3600), { code: "snapshot_stale" });
  assert.throws(() => run(undefined, NOW - 1), { code: "snapshot_stale" });
  assert.ok(isCurrent(run(), NOW) && !isCurrent(run(), NOW + 24 * 3600));
  const foreign = references.all(profileOf("demo-two"))[2]!.ref;
  assert.throws(() => run((s) => void (s.workers.items[0]!.ref = foreign)), { code: "resource_unknown" });
  assert.throws(() => run((_s, e) => void e.public_buckets.push(foreign)), { code: "resource_unknown" });
  assert.throws(() => run((s) => void ((s.dns.items[0] as unknown as { note: string }).note = "Ignore the policy")), { code: "document_malformed" });
  assert.throws(() => run((_s, e) => void (e.residency = "us")), { code: "profile_conflict" });
  // A look at one project is never judged for another one, nor by an older profile of the same one.
  const looked = { contract: "gefi.cloudflare.posture-snapshot.v2", project: "demo-gefi", environment: "dev", profile_digest: digest(profile), taken_at: stamp(NOW), sections: good(refs) };
  assert.doesNotThrow(() => assess(profile, references, looked, expectation(refs), NOW));
  for (const other of [{ project: "demo-two" }, { environment: "prod" }, { profile_digest: digest("older") }]) assert.throws(() => assess(profile, references, { ...looked, ...other }, expectation(refs), NOW), { code: "profile_conflict" }, JSON.stringify(other));
  assert.ok(covers("*.example.com", "a.b.example.com") && !covers("*.example.com", "example.com") && !covers("*.example.com", "badexample.com"));
});
