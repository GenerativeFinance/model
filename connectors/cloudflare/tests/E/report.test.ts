import assert from "node:assert/strict";
import { test } from "node:test";
import { DAY, HOUR, SignalError, digest } from "../../metrics/basics.ts";
import { coverageOf } from "../../metrics/coverage.ts";
import { review } from "../../incident/case.ts";
import { correlate } from "../../incident/changes.ts";
import { SECTIONS, operatorReport, readReport, type ReportSources } from "../../automation/report.ts";
import { runScenario } from "./ops-run.ts";
import { generateSet } from "./ops-scenarios.ts";
import { NOW } from "./world.ts";
import contracts from "./fixtures/model-contracts.json" with { type: "json" };

const seen = await runScenario(generateSet("A").scenarios.find((s) => s.category === "outage_during_job")!);
const found = review(seen.snapshot), later = { ...contracts.limits_hosted, expires_at: "2026-02-01T00:00:00Z" };
const sources = (change: Partial<ReportSources> = {}): ReportSources => ({
  project: "demo-gefi", env: "dev", now: NOW, mode: "observe", snapshot: seen.snapshot, coverage: seen.coverage, review: found, correlations: found.cases.map((c) => correlate(seen.snapshot, c, [])),
  jobs: seen.job ? [seen.job] : [], approvals: [], releases: [], scorecard: contracts.scorecard, limits: later, health: { ...contracts.health_ready, at: "2026-01-08T11:59:00Z" }, phase: null,
  evidence: [{ name: "live_monitoring_window", state: "missing", owner: "operations" }, { name: "old", state: "present", owner: "x" }], ...change,
});

test("the report has nine sections, and says what is wrong", () => {
  const r = operatorReport(sources());
  assert.deepEqual(Object.keys(r.sections), [...SECTIONS]);
  assert.deepEqual([r.controller, r.qualifies, r.integration], ["ready", false, "simulated"]);
  assert.equal(r.sections.infrastructure_health.items.find((i) => i["ref"] === "worker-c")?.["state"], "healthy");
  assert.ok(r.attention.some((a) => a.startsWith("specialist_jobs:")) && r.attention.some((a) => a.startsWith("incidents:")) && r.attention.includes("outstanding_evidence:live_monitoring_window:missing"));
  assert.deepEqual([r.sections.outstanding_evidence.items.length, r.sections.qualification.items[0]?.["status"], r.sections.specialist_jobs.items[0]?.["financial_correctness"]], [1, "not_qualified", "not_assessed"]);
  assert.deepEqual([r.sections.infrastructure_health.state, r.sections.cost.state, r.sections.usage.items.length], ["known", "known", contracts.scorecard.rows.filter((x) => x.dimension === "all" || x.dimension === "model").length]);
  assert.ok(!r.attention.some((a) => a.includes("worker-c")));
  assert.equal(r.sections.cost.items[0]?.["cost_per_accepted_task_microusd"], contracts.scorecard.cost_per_accepted_task);
  assert.deepEqual(readReport(JSON.parse(JSON.stringify(r))), r);
  assert.equal(operatorReport(sources()).digest, r.digest);
});

test("a source that cannot be read is unavailable and asks for attention, and is never an empty good list", () => {
  const r = operatorReport(sources({ snapshot: null, coverage: null, review: null, jobs: null, approvals: null, releases: null, scorecard: null, limits: null, health: null, evidence: null, mode: "halted" }));
  for (const name of SECTIONS) if (name !== "qualification") assert.deepEqual([r.sections[name].state, r.sections[name].items], ["unavailable", []], name);
  assert.equal(readReport(r), r);
  assert.equal(r.attention.filter((a) => a.includes(":source:")).length, 8);
  assert.ok(r.attention.includes("controller:operations:stopped") && r.attention.includes("controller:automation:halted"));
});

test("healthy is written only together with coverage that supports it", () => {
  const state = (change: Partial<ReportSources>): unknown => operatorReport(sources(change)).sections.infrastructure_health.items.find((i) => i["ref"] === "worker-c")?.["state"];
  assert.equal(state({ coverage: [] }), "unknown");
  assert.deepEqual([operatorReport(sources({ coverage: [] })).sections.infrastructure_health.state, operatorReport(sources({ coverage: null })).sections.infrastructure_health.state], ["partial", "unavailable"]);
  assert.equal(state({ coverage: [...seen.snapshot.services.values()].map((f) => coverageOf(f, seen.snapshot.timeline, NOW + DAY)) }), "unknown");
});

test("missing measurements, expired limits and approvals, and old or damaged releases are visible", () => {
  const job = { job: "1".repeat(64), state: "verified", reason: "read_back", damaged: null, open: false, steps: [{ ref: "worker-a", step: "upload", at: NOW, version: null }], unresolved: [], recovers: null, from: NOW, to: NOW, head: null } as const;
  const r = operatorReport(sources({
    scorecard: contracts.scorecard_unpriced, limits: { ...later, expires_at: "2026-01-08T12:00:00Z" }, approvals: [{ ref: "a1", about: "release", askedAt: NOW - HOUR, expiresAt: NOW }, { ref: "a0", about: "budget", askedAt: NOW - DAY, expiresAt: NOW + 1000 }],
    releases: [job, { ...job, job: "2".repeat(64), to: NOW - 2 * DAY }, { ...job, job: "3".repeat(64), damaged: "receipts_unreadable", open: true }, { ...job, job: "4".repeat(64), state: "dispatched", open: true, to: NOW - 9 * DAY }],
  }));
  assert.ok(r.sections.cost.state === "partial" && r.sections.cost.reasons.includes("limits_expired") && r.sections.cost.items[0]?.["cost_per_accepted_task_microusd"] === null);
  assert.deepEqual(r.sections.pending_approvals.items.map((i) => [i["ref"], i["expired"]]), [["a0", false], ["a1", true]]);
  assert.deepEqual(r.sections.active_releases.items.map((i) => [String(i["job"])[0], i["state"]]), [["1", "verified"], ["3", "unknown"], ["4", "dispatched"]]);
  assert.equal(r.sections.active_releases.state, "partial");
  assert.deepEqual(r.attention.filter((a) => a.startsWith("active_releases")), ["active_releases:333333333333:receipts_unreadable", "active_releases:444444444444:dispatched"]);
  const failed = operatorReport(sources({ releases: [{ ...job, state: "failed" }, { ...job, job: "5".repeat(64), unresolved: ["worker-a:upload"] }] }));
  assert.deepEqual(failed.attention.filter((a) => a.startsWith("active_releases")), ["active_releases:111111111111:failed", "active_releases:555555555555:effect_unknown"]);
  const row = { ...contracts.scorecard.rows[0], machine_ms: { known: 5, missing: 2 } };
  const usage = operatorReport(sources({ scorecard: { ...contracts.scorecard, rows: [row] } })).sections.usage;
  assert.deepEqual([usage.state, usage.reasons, usage.items[0]?.["machine_ms_missing"]], ["partial", ["machine_ms_not_measured"], 2]);
  assert.equal(operatorReport(sources({ scorecard: { ...contracts.scorecard, rows: [{ ...row, attempts: -1 }] } })).sections.usage.state, "unavailable");
  assert.equal(operatorReport(sources({ health: { ...contracts.health_ready, at: "2026-01-08T11:00:00Z" } })).controller, "stopped");
});

test("a report that was changed, cut or claims more is refused", () => {
  const r = operatorReport(sources());
  const { usage: _, ...fewer } = r.sections;
  void _;
  const forged = (change: object): object => { const { digest: own, ...body } = { ...r, ...change }; void own; return { ...body, digest: digest(body) }; };
  for (const bad of [forged({ qualifies: true }), forged({ integration: "live" }), forged({ contract: "other" }), forged({ sections: { ...r.sections, usage: { state: "known", reasons: [], items: {} } } }), forged({ sections: { ...r.sections, usage: { state: "good", reasons: ["x"], items: [] } } }), forged({ sections: { ...r.sections, usage: { state: "unavailable", reasons: ["x"], items: [{}] } } }), { ...r, qualifies: true }, { ...r, integration: "live" }, { ...r, attention: [] }, { ...r, extra: 1 }, { ...r, sections: fewer }, { ...r, sections: { ...r.sections, usage: { state: "unavailable", reasons: ["x"], items: [{}] } } }, { ...r, sections: { ...r.sections, usage: { state: "known", reasons: ["x"], items: [] } } }, null]) assert.throws(() => readReport(bad), SignalError);
});
