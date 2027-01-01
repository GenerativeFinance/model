import assert from "node:assert/strict";
import { generateKeyPairSync } from "node:crypto";
import { test, type TestContext } from "node:test";
import { receiptFor, checkReceipt } from "../../audit/receipt.ts";
import { exportChain } from "../../audit/review.ts";
import { digest } from "../../policy/canonical.ts";
import { HostKeys, HostSigner } from "../../policy/signer.ts";
import { stamp } from "../../policy/shape.ts";
import { assess } from "../../posture/assess.ts";
import { reviewProposal, verifyReviewProposal } from "../../posture/review.ts";
import { expectation, good } from "./posture.cases.ts";
import { evaluateSecurityPosture } from "./security-posture-matrix.ts";
import { NOW, profileOf, World } from "./world.ts";

function fixture(t: TestContext, sensitive = false) {
  const subject = profileOf("demo-gefi", "dev", (p) => { p.principals[0]!.sensitive = sensitive; });
  const w = new World([subject, profileOf("demo-two")]);
  t.after(() => w.close());
  const refs = Object.fromEntries(w.references.all(subject).map((entry) => [
    entry.type === "scope" ? entry.alias : entry.resource.alias, entry.ref,
  ]));
  const snapshot = { contract: "gefi.cloudflare.posture-snapshot.v2" as const, project: subject.project,
    environment: subject.environment, profile_digest: digest(subject), taken_at: stamp(NOW), sections: good(refs) };
  return { w, subject, refs, snapshot, expected: expectation(refs),
    caller: { principal: { kind: "agent" as const, id: "demo-gefi-agent" }, task: "task-one", session: "session-one" } };
}

test("complete, incomplete and conflicting synthetic WAF, Access and TLS observations classify consistently", () => {
  const rows = evaluateSecurityPosture();
  assert.deepEqual(rows.flatMap(({ name, expected, actual }) => expected === actual ? [] : [name]), []);
  for (const row of rows.filter(({ name }) => name.startsWith("conflicting"))) {
    assert.equal(row.coverage, "partial", row.name);
    assert.ok(row.observed_rules.length > 0, row.name);
    assert.deepEqual(row.findings, [], row.name);
  }
  assert.equal(rows.find((row) => row.name === "confirmed-weak-mode-on-partial-list")?.findings[0]?.rule, "tls-policy");
});

test("row order does not resolve a conflict and known observations in the section remain reportable", (t) => {
  const { w, subject, snapshot, expected } = fixture(t);
  const waf = snapshot.sections.waf.items;
  waf.push({ ...waf[2]!, log_only: true });
  waf.push({ ...waf[2]!, order: 2, log_only: true });
  const app = snapshot.sections.access.items[0]!;
  app.policies.push({ ...app.policies[0]!, include: ["everyone"] });
  app.session_hours = 48;
  const verdict = () => {
    const result = assess(subject, w.references, snapshot, expected, NOW);
    assert.deepEqual([result.coverage.sections.waf, result.coverage.sections.access], ["partial", "partial"]);
    return result.findings.map(({ rule, subject }) => [rule, subject]);
  };
  const supported = [["waf-log-only", "zone-managed-2"], ["access-policy", "admin.example.com#session"]].sort();
  assert.deepEqual(verdict().sort(), supported);
  waf.reverse();
  app.policies.reverse();
  assert.deepEqual(verdict().sort(), supported);
});

test("an expired credential and a subsequently withdrawn project both stop before provider work", async (t) => {
  const { w, subject } = fixture(t);
  const handle = subject.vault.find((entry) => entry.role === "reader")!.handle;
  const record = (await w.vault.describe(handle))!;
  w.vault.put({ ...record, expires_at: NOW + 2 });
  assert.equal((await w.send(w.read())).status, "ok");
  const touched = w.provider.touched;
  const verified = w.verifications;
  w.now = NOW + 2;
  const expired = await w.send(w.read());
  assert.equal(expired.reason, "credential_inactive");
  w.withdraw("profile", digest(subject));
  const revoked = await w.send(w.read());
  assert.equal(revoked.reason, "profile_revoked");
  assert.deepEqual([w.provider.touched, w.verifications], [touched, verified]);
  assert.ok(w.events().some((event) => event.reason === "credential_inactive"));
  const outward = JSON.stringify([expired, revoked, w.events()]);
  for (const secret of w.vault.canaries()) assert.ok(!outward.includes(secret));
  assert.ok(!outward.includes(subject.account.id));
});

test("mixed-owner evidence in a shared account is refused before a finding or review document", (t) => {
  const { w, subject, snapshot, expected } = fixture(t);
  assert.equal(subject.account.id, w.profile("demo-two").account.id);
  assert.equal(subject.zones[0]!.id, w.profile("demo-two").zones[0]!.id);
  snapshot.sections.access.items.push({ ...snapshot.sections.access.items[0]!, ref: w.ref("app-a", "demo-two") });
  assert.throws(() => assess(subject, w.references, snapshot, expected, NOW), { code: "resource_unknown" });
  assert.equal(w.provider.touched, 0);
});

test("an issued receipt remains checkable after withdrawal while approval replay is denied", async (t) => {
  const { w, subject } = fixture(t);
  const { privateKey, publicKey } = generateKeyPairSync("ed25519");
  const signer = new HostSigner("host-key", privateKey.export({ type: "pkcs8", format: "pem" }).toString());
  const keys = new HostKeys({ "host-key": publicKey.export({ type: "spki", format: "pem" }).toString() });
  const plan = w.plan();
  const approval = w.approve(plan);
  const before = exportChain(w.ledger.journal, subject.project);
  const completed = await w.send(w.change(plan, approval));
  assert.equal(completed.status, "ok");
  assert.ok(completed.attempt);
  const statement = receiptFor(w.ledger, subject.project, completed.attempt, signer, "mock", w.now);
  const touched = w.provider.touched;
  const repeat = await w.send(w.change(plan, approval));
  assert.equal(repeat.reason, "approval_consumed");
  w.withdraw("profile", digest(subject));
  const withdrawn = await w.send(w.change(plan, approval));
  assert.equal(withdrawn.reason, "profile_revoked");
  assert.equal(w.provider.touched, touched);
  const later = exportChain(w.ledger.journal, subject.project);
  const receipt = checkReceipt(statement, keys, later.lines, later.head!);
  assert.deepEqual([receipt.state, receipt.approval?.digest, receipt.integration], ["succeeded", digest(approval), "mock"]);
  assert.throws(() => checkReceipt(statement, keys, before.lines, before.head!), { code: "integrity_failed" });
  assert.deepEqual(receipt.events.map((e) => e.event), ["admitted", "dispatched", "finished"]);
  const outward = JSON.stringify([statement, later, repeat, withdrawn]);
  for (const secret of w.vault.canaries()) assert.ok(!outward.includes(secret));
  assert.ok(!outward.includes(subject.account.id));
});

test("review documents bind the exact observation and distinguish reauthorization at a later epoch", (t) => {
  const { w, subject, snapshot, expected, refs, caller } = fixture(t, true);
  snapshot.sections.workers.items[0]!.preview_urls = true;
  const assessment = assess(subject, w.references, snapshot, expected, NOW);
  const finding = assessment.findings.find((item) => item.subject === "preview_urls#public")!;
  const request = { finding: finding.id, resource: refs["worker-a"]!, proposal_digest: finding.remediation.proposal_digest };
  const evidence = { assessment, snapshot, expected };
  const review = () => reviewProposal(w.ledger, w.references, caller, subject.project, subject.environment, request, evidence, NOW);
  const first = review();
  assert.deepEqual([first.resource, first.snapshot_digest, first.requires], [refs["worker-a"], digest(snapshot), "human_approval"]);
  const verify = (stored: ReturnType<typeof review>) => verifyReviewProposal(w.ledger, w.references, caller, stored, evidence, NOW);
  assert.equal(first.assessment_digest, digest(assessment));
  assert.equal(first.profile_digest, digest(subject));
  assert.deepEqual(verify(first), first);
  assert.throws(() => verify({ ...first, instructions: "Change another setting." }), { code: "integrity_failed" });
  assert.throws(() => verify({ ...first, snapshot_digest: digest({}) }), { code: "integrity_failed" });
  w.ledger.engageHalt();
  assert.throws(review, { code: "halted" });
  w.release();
  w.activate(subject);
  const later = review();
  assert.ok(later.policy_epoch > first.policy_epoch);
  assert.equal(later.proposal_digest, first.proposal_digest);
  assert.notEqual(later.review_digest, first.review_digest);
  assert.throws(() => verify(first), { code: "epoch_stale" });
  assert.deepEqual(verify(later), later);
  w.withdraw("profile", digest(subject));
  assert.throws(review, { code: "profile_revoked" });
  assert.throws(() => verify(later), { code: "profile_revoked" });
  assert.equal(w.provider.touched, 0);
});

test("review refuses expired snapshot evidence even when a caller supplies its former time", (t) => {
  const { w, subject, snapshot, expected, refs, caller } = fixture(t, true);
  snapshot.sections.workers.items[0]!.preview_urls = true;
  const assessment = assess(subject, w.references, snapshot, expected, NOW);
  const finding = assessment.findings.find((item) => item.subject === "preview_urls#public")!;
  const request = { finding: finding.id, resource: refs["worker-a"]!, proposal_digest: finding.remediation.proposal_digest };
  const evidence = { assessment, snapshot, expected };
  const review = () => reviewProposal(w.ledger, w.references, caller, subject.project, subject.environment, request, evidence, NOW);
  assert.equal(review().expires_at, stamp(NOW + 86_400));
  w.now = NOW + 86_400;
  assert.throws(review, { code: "snapshot_stale" });
  assert.equal(w.provider.touched, 0);
});
