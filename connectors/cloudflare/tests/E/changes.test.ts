import assert from "node:assert/strict";
import { test } from "node:test";
import { HOUR, digest } from "../../metrics/basics.ts";
import { review, type CaseFile } from "../../incident/case.ts";
import { correlate, releaseJobs, reviewProposal, unrecordedDeployments, type ReleaseJob } from "../../incident/changes.ts";
import { planRemediation, type RemediationPlan } from "../../incident/remediation.ts";
import { World as ReleaseWorld } from "../../release/certification/world.ts";
import type { Snapshot } from "../../incident/observe.ts";
import { look } from "./evaluate.ts";
import { M, NOW, World, declaredOf, type CaseSpec } from "./world.ts";

const base: CaseSpec = { id: "x", category: "failed_release", seed: 9, traffic: 20_000, sample: 1, faults: [{ kind: "release", ref: "worker-c", ago: 45, share: 2_500 }] };
const recorded = (change: Partial<ReleaseJob> = {}): ReleaseJob => ({
  job: "1".repeat(64), state: "verified", reason: "read_back", damaged: null, open: false, steps: [{ ref: "worker-c", step: "upload", at: NOW - 48 * M, version: "v2" }, { ref: "worker-c", step: "traffic_100", at: NOW - 48 * M, version: null }],
  unresolved: [], recovers: null, from: NOW - 48 * M, to: NOW - 48 * M, head: "2".repeat(64), ...change,
});
async function incident(spec = base): Promise<{ snapshot: Snapshot; file: CaseFile }> {
  const snapshot = await look(new World(spec)), [file] = review(snapshot).cases;
  assert.ok(file);
  return { snapshot, file };
}

test("a deployment is matched by service, time and version, and nothing else", async () => {
  const { snapshot, file } = await incident();
  const receipt = (jobs: ReleaseJob[] | null) => correlate(snapshot, file, jobs).factors.find((f) => f.kind === "deployment_change" && f.receipt !== null)?.receipt;
  const step = recorded().steps[0]!;
  assert.deepEqual([receipt([recorded()]), receipt([]), receipt(null), receipt([recorded({ steps: [{ ...step, ref: "worker-a" }] })]), receipt([recorded({ steps: [{ ...step, at: step.at - HOUR }] })]), receipt([recorded({ steps: [{ ...step, version: "v9" }] })])],
    ["matched", "no_receipt", "not_known", "no_receipt", "no_receipt", "no_receipt"]);
  assert.deepEqual([correlate(snapshot, file, [recorded()]).holds, correlate(snapshot, file, []).holds, correlate(snapshot, file, null).holds], [[], ["deployment_without_receipt:worker-c"], ["release_receipts_unavailable"]]);
  assert.deepEqual([unrecordedDeployments(snapshot, [recorded()]), unrecordedDeployments(snapshot, []), unrecordedDeployments(snapshot, null), unrecordedDeployments(snapshot, [recorded({ damaged: "receipts_unreadable" })])], [[], ["worker-c"], null, null]);
});

test("open, unresolved and damaged jobs hold the environment", async () => {
  const { snapshot, file } = await incident();
  const holds = (change: Partial<ReleaseJob>): string[] => correlate(snapshot, file, [recorded(change)]).holds.map((h) => h.split(":")[0] ?? "");
  assert.deepEqual([holds({ state: "dispatched", open: true }), holds({ unresolved: ["worker-c:upload"] }), holds({ damaged: "receipts_unreadable" })], [["release_in_progress"], ["release_effect_unknown"], ["release_receipts_damaged"]]);
});

test("the factors carry their order, and each hypothesis can be tested", async () => {
  const { snapshot, file } = await incident();
  const found = correlate(snapshot, file, [recorded()]);
  assert.equal(found.established, false);
  assert.equal(found.factors.find((f) => f.kind === "deployment_change" && f.receipt === "matched")?.order, "before");
  assert.ok(found.factors.some((f) => f.kind === "application_failure"));
  const [first] = found.tests;
  assert.ok(first && first.cause === "release" && first.status !== "refuted" && first.supports.length > 0 && first.read.endsWith(":worker-c") && first.statement.length > 20);
  assert.ok(found.tests.some((t) => t.status === "refuted" && t.refutes.length > 0));
  assert.equal(correlate(snapshot, file, [recorded()]).digest, found.digest);
  const kinds = async (faults: CaseSpec["faults"]): Promise<Set<string>> => { const i = await incident({ ...base, faults }); return new Set(correlate(i.snapshot, i.file, []).factors.map((f) => f.kind)); };
  assert.ok((await kinds([{ kind: "queue", ref: "worker-b", ago: 50 }])).has("queue_congestion"));
  assert.ok((await kinds([{ kind: "database", ref: "worker-c", ago: 50, share: 3_000 }])).has("database_error"));
  assert.ok((await kinds([{ kind: "config", ref: "worker-c", ago: 50, share: 3_000 }])).has("configuration_change"));
  assert.ok((await kinds([{ kind: "dependency", ref: "bank-a", ago: 50, share: 3_000 }])).has("dependency_failure"));
  assert.ok((await kinds([{ kind: "permission", ref: "worker-c", ago: 50, share: 3_000 }])).has("permission_change"));
  assert.ok((await kinds([{ kind: "usage", ref: "worker-c", ago: 120 }])).has("usage_spike"));
});

test("the first event of a kind counts, and events of other services or older ones do not", async () => {
  const { snapshot, file } = await incident(), onset = correlate(snapshot, file, []).onset ?? 0;
  const entry = (ref: string, eventTime: number, code: string) => ({ ...snapshot.timeline.entries[0]!, id: `${ref}${eventTime}`, ref, eventTime, code }) as Snapshot["timeline"]["entries"][number];
  const times = (list: ReturnType<typeof entry>[]) => correlate({ ...snapshot, timeline: { ...snapshot.timeline, entries: list } }, file, []).factors.filter((f) => f.kind === "queue_congestion").map((f) => [f.at! - onset, f.order]);
  assert.deepEqual(times([entry("worker-c", onset - 2 * M, "queue_retry"), entry("worker-c", onset - 9 * M, "queue_retry"), entry("worker-c", onset + 20 * M, "queue_retry")]), [[-9 * M, "before"]]);
  assert.deepEqual(times([entry("worker-c", onset + 20 * M, "queue_retry")]), [[20 * M, "with_or_after"]]);
  assert.deepEqual(times([entry("worker-a", onset, "queue_retry"), entry("worker-c", onset - 3 * HOUR, "queue_retry")]), []);
  const undated = { ...file, symptoms: file.symptoms.map((x) => ({ ...x, onset: null })) };
  assert.ok(correlate(snapshot, undated, []).factors.every((f) => f.order === "undated"));
});

test("database errors are named, and without logs nothing is", async () => {
  const faults = [{ kind: "database", ref: "worker-b", ago: 50, share: 3_000 }] as const;
  const { file, snapshot } = await incident({ ...base, faults });
  assert.equal(file.diagnosis.leading?.cause, "database_errors");
  const plan = planRemediation(file, file.fingerprint, snapshot, declaredOf({ ...base, faults }), "operations");
  assert.deepEqual([plan.change, plan.withheld], [null, "database_changes_are_for_people"]);
  assert.equal((await incident({ ...base, faults, missing: ["logs"] })).file.diagnosis.leading, null);
});

const reseal = (plan: RemediationPlan, change: object): RemediationPlan => { const { digest: _, ...body } = { ...plan, ...change }; void _; return { ...body, digest: digest(body) } as RemediationPlan; };

test("a repair proposal passes only when the evidence carries every part of it", async () => {
  const { snapshot, file } = await incident(), jobs = [recorded()], plan = planRemediation(file, file.fingerprint, snapshot, declaredOf(base), "operations"), correlation = correlate(snapshot, file, jobs);
  const check = (p: RemediationPlan, with_ = correlation) => reviewProposal(p, file, file.fingerprint, snapshot, with_, jobs);
  assert.deepEqual(check(plan), []);
  const change = plan.change as { kind: "set_version"; ref: string; from: string; to: string };
  const cases: [object, string][] = [
    [{ change: { ...change, ref: "worker-a" } }, "wrong_service"], [{ change: { ...change, to: "v0" } }, "target_version_not_proven"], [{ change: { ...change, from: "v7" } }, "active_version_differs"],
    [{ executed: true }, "claims_execution"], [{ cause: "queue_congestion" }, "cause_not_supported"], [{ change: { kind: "set_concurrency", ref: "worker-c", from: 1, to: 2 } }, "change_does_not_fit_cause"],
    [{ case: "0" }, "other_case"], [{ rollback: [] }, "rollback_missing"], [{ tests: [] }, "tests_missing"],
  ];
  for (const [part, problem] of cases) assert.ok((check(reseal(plan, part)) as string[]).includes(problem), problem);
  assert.deepEqual(check({ ...plan, owner: "someone" }), ["plan_altered"]);
  assert.deepEqual(check(plan, correlate(snapshot, file, [])), ["environment_on_hold"]);
  const undecided = { ...file, diagnosis: { ...file.diagnosis, leading: null } };
  assert.ok(reviewProposal(plan, undecided, file.fingerprint, snapshot, correlation, jobs).includes("cause_not_determined"));
  const open = { ...file, diagnosis: { ...file.diagnosis, leading: { ...file.diagnosis.leading!, predictions: file.diagnosis.leading!.predictions.map((p) => (p.essential ? { ...p, holds: null } : p)) } } };
  assert.ok(reviewProposal(plan, open, file.fingerprint, snapshot, correlation, jobs).includes("essential_evidence_open"));
  // A version that served only after the trouble began proves nothing, but a verified job does.
  const proven = [recorded({ steps: [{ ref: "worker-c", step: "upload", at: 0, version: "v0" }] }), recorded()];
  assert.deepEqual(reviewProposal(reseal(plan, { change: { ...change, to: "v0" } }), file, file.fingerprint, snapshot, correlation, proven), []);
});

test("jobs of the release engine are read through its own chain check", () => {
  const read = (prepare: (w: ReleaseWorld) => void): ReleaseJob => {
    const w = new ReleaseWorld(), plan = w.plan(w.releaseOf([10, 100]));
    prepare(w);
    w.run(plan, w.approve(plan));
    const [job] = releaseJobs({ jobs: () => [plan.planDigest], read: (j) => w.journal.read(j) }, (c) => (c === "ref-a" ? "worker-c" : null));
    assert.ok(job);
    return job;
  };
  const good = read(() => undefined);
  assert.deepEqual([good.state, good.open, good.unresolved, good.steps.map((s) => s.step)], ["verified", false, [], ["upload", "traffic_10", "traffic_100"]]);
  assert.match(good.steps[0]?.version ?? "", /^ref-version-/);
  const found = read((w) => { w.cloud.faults.set(1, "lost_after"); });
  assert.deepEqual([found.state, found.unresolved, found.steps[0]?.version], ["verified", [], good.steps[0]?.version]);
  const lost = read((w) => { w.cloud.faults.set(1, "lost_before"); });
  assert.deepEqual(lost.unresolved, ["worker-c:upload"]);
  const broken = releaseJobs({ jobs: () => ["a", "b"], read: (j) => { if (j === "a") throw new Error("altered"); return []; } }, () => null);
  assert.deepEqual(broken.map((j) => [j.damaged, j.open]), [["receipts_unreadable", true], ["receipts_missing", true]]);
});

test("correlation keeps release and usage timelines distinct and excludes unavailable events", async () => {
  const { snapshot, file } = await incident({ ...base, faults: [...base.faults, { kind: "usage", ref: "worker-c", ago: 180 }] });
  const first = snapshot.timeline.entries[0]!;
  const events = [
    { ...first, ref: "worker-c", code: "queue_retry" as const, skewed: true },
    { ...first, ref: "worker-c", code: "database_error" as const, observedTime: snapshot.at + 1 },
    { ...first, ref: "worker-c", code: "permission_changed" as const, eventTime: snapshot.at + 1 },
  ];
  const found = correlate({ ...snapshot, timeline: { ...snapshot.timeline, entries: events } }, file, [recorded()]);
  assert.ok(found.factors.some((f) => f.kind === "usage_spike"));
  assert.ok(found.factors.some((f) => f.kind === "deployment_change" && f.receipt === "matched"));
  assert.ok(!found.factors.some((f) => f.kind === "queue_congestion" || f.kind === "database_error" || f.kind === "permission_change"));
});
