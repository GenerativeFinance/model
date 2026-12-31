import assert from "node:assert/strict";
import { test } from "node:test";
import { References } from "../../identity/profile.ts";
import { digest } from "../../policy/canonical.ts";
import { problems, reviewProposal } from "../../posture/review.ts";
import { stamp } from "../../policy/shape.ts";
import { assess } from "../../posture/assess.ts";
import { conclusion, unavailable } from "../../posture/unavailable.ts";
import { type E, expectation, good, type Refs, type S, TOKEN } from "./posture.cases.ts";
import { NOW, profileOf, World } from "./world.ts";

const profile = profileOf("demo-gefi");
const references = new References(Buffer.alloc(32, 11));
const refs: Refs = Object.fromEntries(references.all(profile).map((t) => [t.type === "scope" ? t.alias : t.resource.alias, t.ref]));

function snapshot(sections: S, at = NOW) {
  return { contract: "gefi.cloudflare.posture-snapshot.v2", project: profile.project, environment: profile.environment,
    profile_digest: digest(profile), taken_at: stamp(at), sections };
}
function evaluate(edit: (s: S, e: E) => void = () => {}) {
  const sections = good(refs);
  const expected = expectation(refs);
  edit(sections, expected);
  return assess(profile, references, snapshot(sections), expected, NOW);
}

test("complete classifications require a full rule roster, scoped coverage, and zero missing evidence", () => {
  const clean = evaluate();
  assert.equal(conclusion(clean, []).state, "clean");
  assert.equal(conclusion({ ...clean, judgments: [] }, []).state, "not_established");
  assert.equal(conclusion({ ...clean, judgments: [clean.judgments[1]!, ...clean.judgments.slice(1)] }, []).state, "not_established");
  const incomplete = evaluate((s) => { s.tls.items.length = 0; });
  assert.equal(incomplete.coverage.sections.tls, "partial");
  assert.equal(conclusion(incomplete, []).state, "not_established");
  const snapshotWithGap = snapshot(good(refs));
  snapshotWithGap.sections.storage.items[0]!.cors = null;
  assert.equal(conclusion(clean, unavailable(snapshotWithGap as Parameters<typeof unavailable>[0])).state, "not_established");
});

test("permission evidence identifies an already expired token without printing its provider identity", () => {
  const expired = evaluate((s) => { s.tokens.items[0]!.expires_at = stamp(NOW); });
  assert.equal(expired.findings.find((f) => f.subject === `${TOKEN}#expiry`)?.rule, "token-privilege");
  assert.ok(!JSON.stringify(expired).includes(profile.account.id));
  const recent = evaluate((s) => { s.tokens.items[0]!.expires_at = stamp(NOW - 60); });
  assert.deepEqual(recent.findings.find((f) => f.subject === `${TOKEN}#expiry`)?.observed, { days_left: -1 });
});

test("a resource of the wrong kind cannot stand in for the observed target or policy expectation", () => {
  assert.throws(() => evaluate((s) => { s.tls.items[0]!.ref = refs["worker-a"]!; }), { code: "resource_unknown" });
  assert.throws(() => evaluate((_s, e) => { e.public_buckets.push(refs["worker-a"]!); }), { code: "resource_unknown" });
});

test("a protected host needs evidence about the account DNS-only switch", () => {
  const uncertain = evaluate((s) => { s.tls.items[0]!.dns_only_enforced = null; });
  for (const id of ["waf-reach", "access-reach"]) {
    assert.equal(uncertain.judgments.find((j) => j.rule === id)?.state, "not_assessed");
  }
  const disclosed = evaluate((s) => { s.tls.items[0]!.dns_only_enforced = true; });
  const reach = disclosed.findings.find((f) => f.rule === "access-reach")!;
  assert.equal(reach.resource, null);
  assert.match(reach.remediation.proposal, /account DNS-only setting/);
});

test("conflicting TLS settings cannot be used to prove a fix", () => {
  assert.throws(() => evaluate((s) => { s.tls.items.push({ ...s.tls.items[0]!, min_version: "1.0" }); }),
    { code: "document_malformed" });
});

test("review handoff requires current evidence and the exact update permission for an owned resource", (t) => {
  const subject = profileOf("demo-gefi", "dev", (p) => { p.principals[0]!.sensitive = true; });
  const w = new World([subject, profileOf("demo-two")]);
  t.after(() => w.close());
  const scoped = Object.fromEntries(w.references.all(subject).map((entry) => [entry.type === "scope" ? entry.alias : entry.resource.alias, entry.ref]));
  const sections = good(scoped);
  sections.workers.items[0]!.preview_urls = true;
  sections.access.items[0]!.session_hours = 48;
  sections.dns.items[0]!.proxied = false;
  const expected = expectation(scoped);
  const observed = snapshot(sections);
  observed.profile_digest = digest(subject);
  const assessment = assess(subject, w.references, observed, expected, NOW);
  const finding = assessment.findings.find((f) => f.subject === "preview_urls#public")!;
  const request = { finding: finding.id, resource: finding.resource!, proposal_digest: finding.remediation.proposal_digest };
  const caller = (role: string) => ({ principal: { kind: "agent" as const, id: `demo-gefi-${role}` }, task: "task-one", session: "session-one" });
  const ask = (over = {}, as = caller("agent"), at = NOW, evidence = { assessment, snapshot: observed, expected }) =>
    reviewProposal(w.ledger, w.references, as, "demo-gefi", "dev", { ...request, ...over }, evidence, at);

  assert.deepEqual([ask().resource, ask().requires], [scoped["worker-a"], "human_approval"]);
  assert.throws(() => ask({}, caller("auditor")), { code: "operation_denied" });
  assert.throws(() => ask({ resource: scoped["frozen-a"] }), { code: "operation_denied" });
  assert.throws(() => ask({ resource: w.ref("worker-a", "demo-two") }), { code: "resource_unknown" });
  assert.throws(() => ask({ resource: scoped["app-a"] }), { code: "plan_mismatch" });
  const dns = assessment.findings.find((f) => f.rule === "dns-exposure")!;
  const dnsRequest = { finding: dns.id, resource: dns.resource!, proposal_digest: dns.remediation.proposal_digest };
  assert.throws(() => ask(dnsRequest), { code: "plan_mismatch" });
  const exact = { ...observed, sections: { ...sections, dns: { ...sections.dns, items: [sections.dns.items[0]!] } } };
  const exactAssessment = assess(subject, w.references, exact, expected, NOW);
  const exactDns = exactAssessment.findings.find((f) => f.id === dns.id)!;
  assert.equal(ask({ ...dnsRequest, proposal_digest: exactDns.remediation.proposal_digest }, caller("agent"), NOW,
    { assessment: exactAssessment, snapshot: exact, expected }).resource, scoped["dns-a"]);
  const session = assessment.findings.find((f) => f.rule === "access-policy" && f.subject.endsWith("#session"))!;
  assert.throws(() => ask({ finding: session.id, resource: session.resource, proposal_digest: session.remediation.proposal_digest }),
    { code: "operation_denied" });
  assert.throws(() => ask({ proposal_digest: "0".repeat(64) }), { code: "plan_mismatch" });
  assert.throws(() => ask({}, caller("agent"), NOW + 24 * 3600), { code: "snapshot_stale" });
  const changed = { ...observed, taken_at: stamp(NOW + 1) };
  assert.throws(() => ask({}, caller("agent"), NOW + 1, { assessment, snapshot: changed, expected }), { code: "integrity_failed" });
  const forged = { ...assessment, findings: assessment.findings.map((f) => ({ ...f, resource: scoped["app-a"]! })) };
  assert.throws(() => ask({}, caller("agent"), NOW, { assessment: forged, snapshot: observed, expected }), { code: "integrity_failed" });
  assert.equal(w.provider.calls.length, 0);
});

test("an unlisted reviewer cannot suppress a finding using a policy exception", () => {
  const result = evaluate((s, e) => {
    s.tls.items[0]!.mode = "full";
    e.exceptions.push({ rule: "tls-policy", subject: "mode", ref: refs["zone-a"]!,
      approved_by: "unlisted-reviewer", reason: "Synthetic request", expires_at: stamp(NOW + 3600) });
  });
  assert.equal(result.findings[0]!.exception.state, "none");
  assert.equal(conclusion(result, []).state, "findings");
});

test("reusing a reading under another policy does not confirm an inferred finding", () => {
  const sections = good(refs);
  sections.workers.items[0]!.bindings.push({ name: "API_KEY", type: "plain_text", ref: null, owned: true });
  const expected = expectation(refs);
  const old = assess(profile, references, snapshot(sections, NOW - 60), expected, NOW);
  const current = assess(profile, references, snapshot(sections), expected, NOW);
  assert.equal(problems(current, old)[0]!.certainty, "confirmed");
  const changed = assess(profile, references, snapshot(sections), { ...expected, version: 2 }, NOW);
  assert.equal(problems(changed, old)[0]!.certainty, "once");
  const repeated = assess(profile, references, snapshot(sections, NOW - 60), expected, NOW + 1);
  assert.throws(() => problems(repeated, old), { code: "profile_conflict" });
});

test("cf_assess preserves unavailable evidence without calling a provider", async (t) => {
  const api = await import("../../index.ts");
  const { ConnectorAuthority } = await import("../../policy/connector.ts");
  const w = new World();
  t.after(() => w.close());
  const live = w.profile("demo-gefi");
  const scoped = Object.fromEntries(w.references.all(live).map((entry) => [entry.type === "scope" ? entry.alias : entry.resource.alias, entry.ref]));
  const sections = good(scoped);
  sections.tls.items = [];
  const observed = { ...snapshot(sections), profile_digest: digest(live) };
  const gap = { ...snapshot(good(scoped)), profile_digest: digest(live) };
  gap.sections.dns.items[1]!.origin = null;
  const expected = expectation(scoped);
  const authority = new ConnectorAuthority({
    ledger: w.ledger, references: w.references, credentials: w.credentials, clock: w.clock,
    operations: api.OPERATIONS, approvalSubjectDigest: api.approvalSubjectDigest,
    posture: { get: async (kind, revision) => kind !== "snapshot" ? expected : revision === digest(observed) ? observed : gap },
  });
  const clock = { now: () => NOW * 1000, random: () => 0.5,
    after: (ms: number, done: () => void) => { const timer = setTimeout(done, ms); return () => clearTimeout(timer); } };
  const ctx = api.createHostContext(authority.contextFor({ kind: "agent", id: "demo-gefi-auditor" }, "task-one", "session-one", "demo-gefi", "dev"));
  const connector = api.createConnector({ clock });
  for (const [reading, id, reason] of [[observed, "57", "tls_policy"], [gap, "58", "dns_origin_leak"]] as const) {
    const result = await connector.invoke(ctx, { tool: "cf_assess", input: {
      version: 1, profile: "demo-gefi", env: "dev", requestId: `00000000-0000-4000-8000-0000000000${id}`,
      deadlineMs: 5000, snapshotDigest: digest(reading), ruleSetDigest: digest(expected), page: { limit: 10 },
    } }, { ...authority.ports, handlers: authority.handlers });
    assert.ok(result.status === "partial" && result.tool === "cf_assess", JSON.stringify(result));
    assert.deepEqual(result.data?.findings, []);
    assert.ok(!result.coverage.complete && result.coverage.gaps.includes(`not_assessed_${reason}`));
  }
  assert.equal(w.provider.calls.length, 0);
});
