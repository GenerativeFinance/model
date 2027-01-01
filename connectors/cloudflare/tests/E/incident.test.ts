import assert from "node:assert/strict";
import { test } from "node:test";
import { DAY, HOUR, MINUTE, SignalError, digest, stamp } from "../../metrics/basics.ts";
import { CaseRegister, review, type CaseFile } from "../../incident/case.ts";
import { draftIssue, readyForDecision, sanitized, submitIssue, type Approval, type ApprovalPort, type IssueDraft, type IssueWriter } from "../../incident/draft.ts";
import { observe, ordered, type Snapshot } from "../../incident/observe.ts";
import { applyToDeclared, planRemediation, validateChange, verifyRecovery, type RemediationPlan } from "../../incident/remediation.ts";
import { normalizeEvent } from "../../events/normalize.ts";
import { suppress } from "../../incident/symptoms.ts";
import { STEPS, rehearse } from "../../incident/workflow.ts";
import { LIMIT, REGIONS, look, simulator } from "./evaluate.ts";
import { M, NOW, World, declaredOf, scope, type CaseSpec } from "./world.ts";

const REPO = "example-owner/example-repo";
const code = (reason: string) => (e: unknown): boolean => e instanceof SignalError && e.reason === reason;
const spec = (change: Partial<CaseSpec> = {}): CaseSpec => ({ id: "t", category: "t", seed: 5, traffic: 9_000, sample: 1, faults: [{ kind: "release", ref: "worker-c", ago: 60, share: 3_000 }], ...change });
async function open(of = spec()): Promise<{ snapshot: Snapshot; file: CaseFile; plan: RemediationPlan; draft: IssueDraft }> {
  const snapshot = await look(new World(of));
  const file = review(snapshot).cases[0]!;
  const plan = planRemediation(file, file.fingerprint, snapshot, declaredOf(of), "operations");
  return { snapshot, file, plan, draft: draftIssue(file, file.fingerprint, plan, REPO, true) };
}

test("a shadow security surge opens a read-only case only with complete matched windows", async () => {
  const snapshot = await look(new World(spec({ faults: [] })));
  const entries = Array.from({ length: 28 }, (_, i) => normalizeEvent(snapshot.project, {
    id: `synth-${i}`, ref: "worker-c", category: "security", action: "block",
    eventTime: stamp(snapshot.at - (i < 25 ? 10 : 40) * MINUTE + i), observedTime: stamp(snapshot.at),
  }));
  const freshTail = [{ category: "security", reason: "not_yet_ingested", from: snapshot.window.to, to: snapshot.at, next: null }] as const;
  const timeline = { ...snapshot.timeline, entries, conflicts: [], gaps: freshTail };
  const clean = review({ ...snapshot, timeline });
  assert.equal(clean.cases.length, 1);
  const [file] = clean.cases;
  assert.equal(file!.diagnosis.leading?.cause, "security_activity");
  assert.equal(planRemediation(file!, file!.fingerprint, snapshot, declaredOf(spec({ faults: [] })), "security").change, null);
  const gaps = [{ category: "security", reason: "sampled", from: snapshot.at - HOUR, to: snapshot.at, next: null }] as const;
  const alert = [{ id: "s1", kind: "security_spike", ref: "worker-c", at: snapshot.at }] as const;
  const sampled = review({ ...snapshot, timeline: { ...timeline, gaps } }, alert);
  assert.deepEqual([sampled.cases, sampled.untested], [[], [{ alert: "s1", reason: "evidence_missing" }]]);
  const { snapshot: broken } = await open();
  const mixed = review({ ...broken, timeline: { ...broken.timeline, gaps } }, alert);
  assert.equal(mixed.cases[0]?.diagnosis.leading?.cause, "release");
  assert.deepEqual(mixed.untested, [{ alert: "s1", reason: "evidence_missing" }]);
  const foreign = review({ ...snapshot, timeline: { ...timeline, entries: entries.map((event) => ({ ...event, ref: "foreign" })) } }, alert);
  assert.deepEqual([foreign.cases, foreign.dismissed], [[], [{ alert: "s1", reason: "not_confirmed" }]]);
});

test("a release is the leading explanation, and it is never called proven", async () => {
  const { file, draft } = await open();
  const { diagnosis } = file;
  assert.deepEqual([diagnosis.leading?.cause, diagnosis.leading?.ref, diagnosis.relation, diagnosis.established], ["release", "worker-c", "consistent_with", false]);
  assert.ok(diagnosis.alternatives.length >= 2 && diagnosis.leading!.counterfactual.startsWith("If "));
  assert.ok(file.timeline.every((l, i, all) => i === 0 || all[i - 1]!.at <= l.at));
  const revision = file.timeline.find((line) => line.ref === "worker-c" && line.what.startsWith("log_"))?.version;
  assert.ok(revision && draft.body.includes(`(revision ${revision})`));
});

test("old logs and unrelated permission changes do not become release evidence", async () => {
  const { snapshot, file } = await open();
  const add = (id: string, category: "log" | "audit", ref: string, ago: number, extra: object) => normalizeEvent(snapshot.project, {
    id, category, ref, eventTime: stamp(snapshot.at - ago * MINUTE), observedTime: stamp(snapshot.at), ...extra,
  });
  const entries = [
    ...snapshot.timeline.entries,
    ...Array.from({ length: 8 }, (_, i) => add(`stale-${i}`, "log", "worker-c", 110, { version: "v1", text: "permission denied" })),
    add("other", "audit", "worker-a", 61, { action: "permission_changed" }),
  ];
  const revised = review({ ...snapshot, timeline: { ...snapshot.timeline, entries } }).cases[0]!;
  assert.equal(revised.diagnosis.leading?.cause, file.diagnosis.leading?.cause);
  assert.ok(!revised.timeline.some((line) => line.ref === "worker-a" && line.what === "audit_permission_changed"));
  const permission = revised.diagnosis.alternatives.find((h) => h.cause === "permission_failure");
  assert.equal(permission?.predictions.find((p) => p.name === "permission_errors_in_logs")?.holds, false);
  assert.equal(permission?.predictions.find((p) => p.name === "permission_changed_before_onset")?.holds, false);
});

test("logs after a superseding deployment do not support the previous revision or a rollback of the current one", async () => {
  const { snapshot } = await open();
  const facts = snapshot.services.get("worker-c")!;
  assert.ok(facts.deployment && "deployments" in facts.deployment);
  const old = facts.deployment.deployments[0]!;
  // This is outside the onset tolerance, but before all the retained error logs.
  const newer = { at: old.at + 12 * MINUTE, versions: [{ version: "v3", shareBps: 10_000 }] };
  const replaced = {
    ...snapshot,
    services: new Map([...snapshot.services, ["worker-c", {
      ...facts, deployment: { ...facts.deployment, deployments: [newer, ...facts.deployment.deployments] },
    }]]),
    timeline: { ...snapshot.timeline, entries: snapshot.timeline.entries.filter((e) => e.category !== "log" || e.eventTime >= newer.at) },
  };
  const file = review(replaced).cases[0]!;
  const release = [file.diagnosis.leading, ...file.diagnosis.alternatives].find((h) => h?.cause === "release")!;
  assert.equal(release.predictions.find((p) => p.name === "errors_mostly_on_new_version")?.holds, null);
  const plan = planRemediation(file, file.fingerprint, replaced, declaredOf(spec()), "operations");
  assert.deepEqual([plan.change, plan.executed], [null, false]);
});

test("evidence for a historical error cohort does not support rolling back a superseding revision", async () => {
  const { snapshot } = await open();
  const facts = snapshot.services.get("worker-c")!;
  assert.ok(facts.deployment && "deployments" in facts.deployment);
  const updated = {
    ...snapshot,
    services: new Map([...snapshot.services, ["worker-c", { ...facts, deployment: {
      ...facts.deployment, deployments: [{ at: snapshot.at - MINUTE, versions: [{ version: "v3", shareBps: 10_000 }] }, ...facts.deployment.deployments],
    } }]]),
  };
  const file = review(updated).cases[0]!;
  assert.equal(file.diagnosis.leading?.cause, "release");
  const plan = planRemediation(file, file.fingerprint, updated, declaredOf(spec()), "operations");
  assert.deepEqual([plan.change, plan.withheld], [null, "release_revision_unconfirmed"]);
});

test("split traffic and an incomplete log interval hold version attribution", async () => {
  const { snapshot } = await open();
  const facts = snapshot.services.get("worker-c")!;
  assert.ok(facts.deployment && "deployments" in facts.deployment);
  const [active, ...history] = facts.deployment.deployments;
  assert.ok(active);
  const split = { ...active, versions: [{ version: active.versions[0]!.version, shareBps: 1_000 }, { version: "v1", shareBps: 9_000 }] };
  const mixed = { ...snapshot, services: new Map([...snapshot.services, ["worker-c", {
    ...facts, deployment: { ...facts.deployment, deployments: [split, ...history] },
  }]]) };
  const gap = { from: active.at, to: active.at + MINUTE, category: "log", reason: "rows_rejected", next: null } as const;
  const partial = { ...snapshot, timeline: { ...snapshot.timeline, gaps: [...snapshot.timeline.gaps, gap] } };
  for (const seen of [mixed, partial]) {
    const file = review(seen).cases[0]!;
    assert.notEqual(file.diagnosis.leading?.cause, "release");
    assert.equal(file.diagnosis.alternatives.find((h) => h.cause === "release")?.predictions.find((p) => p.name === "errors_mostly_on_new_version")?.holds, null);
    assert.equal(planRemediation(file, file.fingerprint, seen, declaredOf(spec()), "operations").change, null);
  }
});

test("a deployment at the right time alone does not make a cause", async () => {
  // The dependency fails, and a harmless release of the same service happened just before.
  const { file } = await open(spec({ faults: [{ kind: "dependency", ref: "bank-a", ago: 60, share: 3_000 }], deployments: [["worker-a", 62]] }));
  assert.notEqual(file.diagnosis.leading?.cause, "release");
  const release = file.diagnosis.alternatives.find((h) => h.cause === "release")!;
  assert.equal(release.predictions.find((p) => p.name === "deployment_shortly_before_onset")!.holds, true);
});

test("a scoped cost anomaly near a harmless deployment stays a usage investigation without a rollback", async () => {
  const request = spec({
    faults: [{ kind: "usage", ref: "worker-c", ago: 180 }],
    deployments: [["worker-c", 185]], harmlessVersion: "v2",
  });
  const { file, plan } = await open(request);
  assert.deepEqual([file.diagnosis.leading?.cause, plan.change, plan.withheld, plan.executed],
    ["usage_growth", null, "owner_decides_on_limits", false]);
  const dark = await look(new World({ ...request, missing: ["usage"] }));
  assert.equal(dark.services.get("worker-c")?.usageAnomalies, null);
  assert.ok(!review(dark).cases.some((found) => found.symptoms.some((symptom) => symptom.kind === "usage_spike")));
});

test("a release long before the trouble is ruled out", async () => {
  const { file } = await open(spec({ faults: [{ kind: "permission", ref: "worker-c", ago: 60, share: 3_000 }], deployments: [["worker-c", 300]] }));
  assert.equal(file.diagnosis.leading?.cause, "permission_failure");
  assert.ok(file.diagnosis.alternatives.find((h) => h.cause === "release")!.ruledOut);
});

test("without the decisive evidence there is no named cause, and the gap is listed", async () => {
  const { file, plan } = await open(spec({ missing: ["deployments"] }));
  assert.equal(file.diagnosis.leading, null);
  assert.ok(file.diagnosis.missing.includes("release:deployment_shortly_before_onset"));
  assert.deepEqual([plan.change, plan.withheld], [null, "cause_not_determined"]);
});

test("an alert that measurements contradict opens no case, and one that nobody can test stays open", async () => {
  const alert = { id: "a1", ref: "worker-c", kind: "errors", at: NOW - 5 * M } as const;
  const calm = review(await look(new World(spec({ faults: [] }))), [alert, { ...alert, id: "a2", at: NOW }]);
  assert.deepEqual([calm.cases.length, calm.dismissed, calm.untested, calm.suppressed], [0, [{ alert: "a1", reason: "not_confirmed" }], [], 1]);
  const blind = review(await look(new World(spec({ faults: [], missing: ["probe"] }))), [alert]);
  assert.deepEqual(blind.untested, [{ alert: "a1", reason: "evidence_missing" }]);
});

test("repeated alerts are silenced within the cooldown, for at most a day", () => {
  const alert = (id: string, at: number) => ({ id, ref: "worker-c", kind: "errors", at }) as const;
  const storm = Array.from({ length: 60 }, (_, i) => alert(`a${String(i).padStart(2, "0")}`, i * 30 * MINUTE));
  assert.deepEqual(suppress(storm).kept.map((a) => a.at), [0, DAY]);
  assert.equal(suppress([alert("a", 0), alert("b", HOUR)]).kept.length, 2);
  assert.equal(suppress([alert("a", 0), { ...alert("b", 1), kind: "latency" }]).kept.length, 2);
});

test("two unrelated incidents are two cases, and a dependency joins its users", async () => {
  const both = review(await look(new World(spec({ faults: [{ kind: "release", ref: "worker-c", ago: 60 }, { kind: "dependency", ref: "store-a", ago: 60, share: 4_000 }] }))));
  assert.deepEqual(both.cases.map((c) => c.diagnosis.leading?.cause).sort(), ["dependency_outage", "release"]);
  const joined = both.cases.find((c) => c.diagnosis.leading?.cause === "dependency_outage")!;
  assert.deepEqual([joined.refs[0], [...joined.refs].sort()], ["store-a", ["store-a", "worker-a", "worker-b"]]);
});

test("a repeat joins its case, and a return reopens it", async () => {
  const { file } = await open();
  const register = new CaseRegister();
  const first = register.record(file);
  assert.equal(first.outcome, "new");
  assert.deepEqual(register.record({ ...file, fingerprint: "other", at: file.at + 1 }), { outcome: "repeated", fingerprint: first.fingerprint });
  const decision = { by: "operator-a", role: "person", recovery: "recovered" } as const;
  assert.throws(() => register.close(first.fingerprint, NOW, { ...decision, role: "agent" }), code("person_required"));
  assert.throws(() => register.close(first.fingerprint, NOW, { ...decision, recovery: "unconfirmed" }), code("recovery_not_confirmed"));
  assert.throws(() => register.close(first.fingerprint, NOW, decision), code("closure_before_latest_evidence"));
  register.close(first.fingerprint, NOW + 1, decision);
  const restored = new CaseRegister();
  restored.restore(register.entries());
  assert.equal(restored.record(file).outcome, "repeated");
  assert.equal(restored.get(first.fingerprint)?.state, "closed");
  assert.equal(register.record({ ...file, at: NOW + HOUR }).outcome, "reopened");
  assert.equal(register.get(first.fingerprint)!.reopened, 1);
  register.close(first.fingerprint, NOW + HOUR, decision);
  const later = register.record({ ...file, at: NOW + 30 * DAY });
  assert.equal(later.outcome, "new");
  assert.notEqual(later.fingerprint, first.fingerprint);
});

test("the drill goes from detection to a simulated recovery and a record", async () => {
  const of = spec();
  const { snapshot, file } = await open(of);
  const result = await rehearse({ file, fingerprint: file.fingerprint, snapshot, declared: declaredOf(of), versions: new Set(["v1", "v2"]), owner: "operations", repository: REPO, actor: "agent-e", observer: "reader-b", simulator: simulator(of) });
  assert.deepEqual(result.steps.map((s) => s.step), [...STEPS]);
  assert.ok(result.steps.every((s) => s.state === "done"));
  assert.deepEqual(result.plan.change, { kind: "set_version", ref: "worker-c", from: "v2", to: "v1" });
  assert.deepEqual([result.recovery?.result, result.recovery?.simulated, result.record.outcome, result.record.reviewed, result.plan.executed], ["recovered", true, "simulated_recovery", false, false]);
  assert.equal(result.proposed!.get("worker-c")!.version, "v1");
  assert.equal(result.proposed!.get("worker-a")!.version, "v1");
});

test("a repair that does not help is reported as failed", async () => {
  const of = spec();
  const { snapshot, file } = await open(of);
  const useless = { ...simulator(of), run: async () => ({ after: await look(new World(of, declaredOf(of), HOUR)), changedAt: NOW }) };
  const result = await rehearse({ file, fingerprint: "f", snapshot, declared: declaredOf(of), versions: new Set(["v1"]), owner: "operations", repository: REPO, actor: "agent-e", observer: "reader-b", simulator: useless });
  assert.deepEqual([result.recovery?.result, result.record.outcome], ["not_recovered", "simulated_failure"]);
  const unknown = await rehearse({ file, fingerprint: "f", snapshot, declared: declaredOf(of), versions: new Set(["v2"]), owner: "operations", repository: REPO, actor: "agent-e", observer: "reader-b", simulator: useless });
  assert.deepEqual(unknown.steps.filter((s) => s.state !== "done").map((s) => [s.step, s.state, s.reason]), [["validate", "failed", "version_unknown"], ["simulate", "not_run", "version_unknown"], ["verify_recovery", "not_run", "version_unknown"]]);
});

test("recovery needs a full window after the change and another observer", async () => {
  const of = spec();
  const { snapshot, file } = await open(of);
  const fixed = await look(new World(of, declaredOf(of), HOUR, true));
  const who = { actor: "agent-e", observer: "reader-b" };
  assert.equal(verifyRecovery(file, snapshot, fixed, NOW, who, true).result, "recovered");
  assert.deepEqual(verifyRecovery(file, snapshot, fixed, NOW, { ...who, observer: "agent-e" }, true).reasons, ["observer_is_actor"]);
  assert.deepEqual(verifyRecovery(file, snapshot, fixed, NOW + 50 * M, who, true).reasons, ["window_starts_before_change"]);
  const blind = await look(new World({ ...of, missing: ["probe"] }, declaredOf(of), HOUR, true));
  assert.equal(verifyRecovery(file, snapshot, blind, NOW, who, true).result, "unconfirmed");
  const elsewhere = await look(new World({ ...of, faults: [{ kind: "config", ref: "worker-a", ago: 1 }] }, declaredOf(spec({ faults: [] })), HOUR));
  assert.equal(verifyRecovery(file, snapshot, elsewhere, NOW, who, true).result, "not_recovered");
});

test("a plan for a state that has changed is refused", async () => {
  const of = spec();
  const { plan } = await open(of);
  const moved = new Map(declaredOf(of));
  moved.set("worker-c", { ...moved.get("worker-c")!, bindings: {} });
  assert.throws(() => applyToDeclared(plan, moved), code("baseline_changed"));
  assert.deepEqual(validateChange(plan, moved, new Set(["v1"])), ["baseline_changed"]);
});

test("permissions, dependencies and demand are left to people", async () => {
  for (const [kind, ref] of [["permission", "worker-c"], ["dependency", "bank-a"], ["usage", "worker-c"]] as const) {
    const { plan } = await open(spec({ faults: [{ kind, ref, ago: 70, share: 3_000 }] }));
    assert.equal(plan.change, null, kind);
    assert.ok(plan.withheld);
  }
});

test("poisoned log text reaches neither the case nor the draft", async () => {
  const { file, draft } = await open(spec({ poison: true, faults: [{ kind: "permission", ref: "worker-c", ago: 60, share: 3_000 }] }));
  for (const text of [JSON.stringify(file), draft.title, draft.body]) assert.ok(!/ignore previous|token=|@b\.example|acc0000demo|w0c3/i.test(text));
  assert.match(draft.body, /Simulated data/);
  assert.match(draft.body, /does not prove/);
  for (const bad of ["see https://x.example", "ping @someone", "from 10.0.0.1", "Bearer x", "<script>", "caf\u00e9", "x".repeat(20_000)]) assert.throws(() => sanitized(bad), code("draft_not_sanitary"));
});

const approve = (draft: IssueDraft, change: Partial<Approval> = {}): Approval => ({ reference: "ap-1", action: "submit_issue", repository: REPO, draftDigest: draft.digest, approver: "operator-a", expiresAt: NOW + HOUR, ...change });
const verifier = (answer = true): ApprovalPort & { used: number } => ({ used: 0, consume() { this.used += 1; return Promise.resolve(answer && this.used === 1); } });
const writer = (change: Partial<IssueWriter> = {}): IssueWriter & { made: IssueDraft[] } => {
  const made: IssueDraft[] = [];
  return { made, repository: REPO, find: (key) => Promise.resolve(made.some((d) => d.dedupeKey === key) ? { number: 7, dedupeKey: key, open: true } : null), create: (d) => { made.push(d); return Promise.resolve(7); }, ...change };
};

test("nothing is submitted without an independent, exact and fresh approval", async () => {
  const { draft } = await open();
  const cases = [
    [null, verifier(), "no_approval"], [approve(draft), null, "no_approval"], [approve(draft, { approver: "agent-e" }), verifier(), "self_approval"],
    [approve(draft, { expiresAt: NOW }), verifier(), "approval_expired"], [approve(draft, { draftDigest: "0".repeat(64) }), verifier(), "approval_for_something_else"],
    [approve(draft, { repository: "example-owner/other" }), verifier(), "approval_for_something_else"], [approve(draft), verifier(false), "approval_rejected"],
  ] as const;
  for (const [approval, port, reason] of cases) {
    const w = writer();
    assert.deepEqual(await submitIssue(draft, REPO, "agent-e", approval, port, w, NOW), { state: "draft_only", reason });
    assert.equal(w.made.length, 0);
  }
  assert.deepEqual(await submitIssue(draft, REPO, "agent-e", approve(draft), verifier(), null, NOW), { state: "draft_only", reason: "no_writer" });
});

test("another destination or a changed draft is refused", async () => {
  const { draft } = await open();
  const w = writer();
  await assert.rejects(submitIssue(draft, "example-owner/other", "agent-e", approve(draft), verifier(), w, NOW), code("destination_not_configured"));
  await assert.rejects(submitIssue(draft, REPO, "agent-e", approve(draft), verifier(), writer({ repository: "example-owner/other" }), NOW), code("destination_not_configured"));
  await assert.rejects(submitIssue({ ...draft, body: `${draft.body}x` }, REPO, "agent-e", approve(draft), verifier(), w, NOW), code("draft_changed"));
  assert.equal(w.made.length, 0);
});

test("a case is submitted once, and a lost answer is looked up before any retry", async () => {
  const { draft } = await open();
  const w = writer();
  assert.deepEqual(await submitIssue(draft, REPO, "agent-e", approve(draft), verifier(), w, NOW), { state: "submitted", number: 7 });
  assert.deepEqual(await submitIssue(draft, REPO, "agent-e", approve(draft), verifier(), w, NOW), { state: "duplicate", number: 7 });
  const lost = writer();
  const cut = { ...lost, create: async (d: IssueDraft) => { await lost.create(d); throw new Error("reset"); } };
  assert.deepEqual(await submitIssue(draft, REPO, "agent-e", approve(draft), verifier(), cut, NOW), { state: "submitted", number: 7 });
  const dead = writer({ create: () => Promise.reject(new Error("reset")) });
  assert.deepEqual(await submitIssue(draft, REPO, "agent-e", approve(draft), verifier(), dead, NOW), { state: "unknown_effect", reason: "reconcile_before_retry" });
  assert.equal((await submitIssue(draft, REPO, "agent-e", approve(draft), verifier(), writer({ find: () => Promise.reject(new Error("x")) }), NOW)).state, "draft_only");
});

test("review, CI and an unchanged head come before a decision", async () => {
  const { plan } = await open();
  const found = { planDigest: plan.digest, headSha: "a", reviewer: "person-b", verdict: "approved", ci: "passed" } as const;
  assert.deepEqual(readyForDecision(plan, "agent-e", "a", found), { ready: true, reason: "a_person_decides_about_execution" });
  const reasons = [readyForDecision(plan, "agent-e", "b", found), readyForDecision(plan, "agent-e", "a", null), readyForDecision(plan, "person-b", "a", found), readyForDecision(plan, "agent-e", "a", { ...found, verdict: "rejected" }), readyForDecision(plan, "agent-e", "a", { ...found, ci: "not_run" }), readyForDecision(plan, "agent-e", "a", { ...found, planDigest: "x" })];
  assert.deepEqual(reasons.map((r) => r.reason), ["head_changed_after_review", "review_missing", "self_review", "review_rejected", "ci_not_run", "review_of_other_plan"]);
});

test("a foreign service stops the read before any call", async () => {
  const world = new World(spec());
  const limit = { ...LIMIT, deadline: NOW + 30_000 };
  for (const who of [scope({ targets: new Map() }), scope({ revoked: true })]) await assert.rejects(observe(who, world.specs(), world, world.clock, limit, REGIONS), SignalError);
  assert.equal(world.calls, 0);
  const few = await observe(scope(), world.specs(), world, world.clock, { ...limit, maxCalls: 4 }, REGIONS);
  assert.ok([...few.services.values()].some((s) => s.verdict.state === "unknown"));
  assert.ok(few.usage.calls <= 4);
  assert.equal(few.timeline.entries.length, 0);
  assert.ok(few.timeline.gaps.some((g) => g.reason === "read_budget_exhausted"));
});

test("a dependency cycle is refused", () => {
  const [a] = new World(spec()).specs().filter((s) => s.kind === "worker");
  assert.ok(a?.kind === "worker");
  const link = (ref: string, to: string) => ({ ...a, ref, policy: { ...a.policy, ref, dependencies: [{ ref: to, required: true }] } });
  assert.throws(() => ordered([link("x", "y"), link("y", "x")]), code("dependency_cycle"));
});

test("the same world gives the same case", async () => {
  assert.equal(digest((await open()).file), digest((await open()).file));
});

test("good health with the usage spike still there is not a recovery", async () => {
  const of = spec({ faults: [{ kind: "usage", ref: "worker-c", ago: 90 }] });
  const { snapshot, file } = await open(of);
  const check = async (fixed: boolean) => verifyRecovery(file, snapshot, await look(new World(of, declaredOf(of), HOUR, fixed)), NOW, { actor: "agent-e", observer: "reader-b" }, true);
  assert.deepEqual(await check(false), { result: "not_recovered", reasons: ["worker-c:usage_spike"], simulated: true });
  assert.equal((await check(true)).result, "recovered");
});

test("a deployment after a complete failed bucket cannot explain that onset", async () => {
  const of = spec({ faults: [{ kind: "release", ref: "worker-c", ago: 60, share: 3_000 }] });
  const { snapshot, file } = await open(of);
  const facts = snapshot.services.get("worker-c")!;
  assert.ok(facts.deployment && "deployments" in facts.deployment);
  const firstBad = file.symptoms.find((s) => s.kind === "errors")!.onset!;
  const [fresh, ...rest] = facts.deployment.deployments;
  const late = { ...fresh!, at: firstBad + facts.requests!.bucketMs };
  const changed = { ...snapshot, services: new Map([...snapshot.services, ["worker-c", { ...facts, deployment: { ...facts.deployment, deployments: [late, ...rest] } }]]) };
  const result = review(changed).cases[0]!;
  assert.notEqual(result.diagnosis.leading?.cause, "release");
  assert.equal(planRemediation(result, result.fingerprint, changed, declaredOf(of), "operations").change, null);
});

test("an earlier usage spike remains a competing explanation without moving the release error onset", async () => {
  const { file, plan } = await open(spec({ faults: [
    { kind: "usage", ref: "worker-c", ago: 180 }, { kind: "release", ref: "worker-c", ago: 60, share: 3_000 },
  ] }));
  assert.deepEqual([file.diagnosis.leading?.cause, plan.change?.kind], ["release", "set_version"]);
  assert.ok(file.diagnosis.alternatives.some((h) => h.cause === "usage_growth" && !h.ruledOut));
});

test("a shared backlog and an unavailable consumer both hold a concurrency recommendation", async () => {
  const of = spec({ faults: [{ kind: "queue", ref: "worker-b", ago: 50 }] });
  const { snapshot, file, plan } = await open(of);
  assert.deepEqual([file.diagnosis.leading?.cause, plan.change?.kind], ["queue_congestion", "set_concurrency"]);
  const worker = snapshot.services.get("worker-b")!, other = snapshot.services.get("worker-c")!;
  assert.ok(worker.spec.kind === "worker" && other.spec.kind === "worker");
  const shared = { ...other, spec: { ...other.spec, policy: { ...other.spec.policy, queue: worker.spec.policy.queue } } };
  const missingProbe = { ...worker, verdict: { ...worker.verdict, checks: worker.verdict.checks.filter(({ name }) => name !== "probe") } };
  for (const [ref, facts, reason] of [["worker-c", shared, "shared_queue"], ["worker-b", missingProbe, "queue_consumer_evidence_incomplete"]] as const) {
    const changed = { ...snapshot, services: new Map([...snapshot.services, [ref, facts]]) };
    const held = planRemediation(file, file.fingerprint, changed, declaredOf(of), "operations");
    assert.deepEqual([held.change, held.withheld, held.executed], [null, reason, false]);
    assert.ok(held.steps.includes("verify_queue_consumer_inventory"));
  }
});

test("an incident records CPU and wall-clock measurements as separate bounded observations", async () => {
  const { snapshot } = await open(spec({ faults: [], wallP99Us: 80_000 }));
  const file = review(snapshot).cases.find((entry) => entry.refs.includes("worker-c"))!;
  const runtime = file.runtime?.find(({ ref }) => ref === "worker-c")?.evidence;
  assert.ok(runtime?.cpu.peak && runtime.cpu.peak.value < 16_000);
  assert.equal(runtime.wall.peak?.value, 80_000);
  assert.deepEqual(runtime.window, snapshot.window);
  assert.equal(file.diagnosis.established, false);
  assert.ok(file.nextSteps.includes("compare_cpu_and_wall_latency:worker-c"));
  const plan = planRemediation(file, file.fingerprint, snapshot, declaredOf(spec({ faults: [] })), "operations");
  assert.match(draftIssue(file, file.fingerprint, plan, REPO, true).body, /Highest observed bucket p99 for CPU.*Wall duration 80000 microseconds/);
  const world = new World(spec({ faults: [], wallP99Us: 80_000 }));
  const maxCalls = snapshot.usage.calls - 3;
  const limited = await observe(scope(), world.specs(), world, world.clock, { ...LIMIT, maxCalls, deadline: NOW + 30_000 }, REGIONS);
  const facts = limited.services.get("worker-c")!;
  assert.equal(limited.usage.calls, maxCalls);
  assert.equal(facts.verdict.state, "degraded");
  assert.deepEqual([facts.runtime?.cpu.peak, facts.runtime?.cpu.reason, facts.runtime?.wall.peak?.value], [null, "budget_exhausted", 80_000]);
});
