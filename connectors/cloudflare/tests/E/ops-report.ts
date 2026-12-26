/** Prints an example of the operator report, made from invented worlds. `node tests/E/ops-report.ts` */
import { review } from "../../incident/case.ts";
import { correlate } from "../../incident/changes.ts";
import { operatorReport } from "../../automation/report.ts";
import { runScenario } from "./ops-run.ts";
import { generateSet } from "./ops-scenarios.ts";
import { M, NOW } from "./world.ts";
import contracts from "./fixtures/model-contracts.json" with { type: "json" };

const all = generateSet("A").scenarios, pick = (category: string) => runScenario(all.find((s) => s.category === category)!);
const outage = await pick("outage_during_job"), release = await pick("release_effect_unknown"), calm = await pick("quiet_control");
const found = review(outage.snapshot);
const report = operatorReport({
  project: "demo-gefi", env: "dev", now: NOW, mode: "observe", snapshot: outage.snapshot, coverage: outage.coverage, review: found,
  correlations: found.cases.map((c) => correlate(outage.snapshot, c, release.releases)), jobs: [outage.job, calm.job].flatMap((j) => (j ? [j] : [])),
  approvals: [{ ref: "approval-request-1", about: "release", askedAt: NOW - 50 * M, expiresAt: NOW + 10 * M }], releases: release.releases,
  scorecard: contracts.scorecard, limits: contracts.limits_hosted, health: { ...contracts.health_ready, at: "2026-01-08T11:59:00Z" }, phase: { simulated: true, windows: [], haltRecoveryBps: 0, independentReview: null },
  evidence: [
    { name: "live_monitoring_window", state: "not_run", owner: "operations" }, { name: "independent_incident_labels", state: "missing", owner: "independent_person" },
    { name: "financial_evaluation_receipt", state: "missing", owner: "model_owner" }, { name: "shadow_scenarios", state: "simulated_only", owner: "operations" },
  ],
});
process.stdout.write(`${JSON.stringify(report, null, 1)}\n`);
