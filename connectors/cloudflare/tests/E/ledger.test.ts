/** The bridge to the operational ledger, against the real ledger code of this repository. */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import type { AuditRecord } from "../../contracts/v1/ports.ts";
import { digest, SignalError } from "../../metrics/basics.ts";
import { UNMEASURED, fromAutomation, fromRelease, fromToolCall, haltCommand, toLedger, type Attempt, type Command, type Host } from "../../automation/ledger.ts";
import type { Receipt } from "../../automation/engine.ts";
import { World as ReleaseWorld } from "../../release/certification/world.ts";
import { runScenario } from "./ops-run.ts";
import { generateSet } from "./ops-scenarios.ts";

const root = fileURLToPath(new URL("../../../../", import.meta.url));
const python = process.env["GEFI_MODEL_PYTHON"] ?? `${root}.venv/bin/python`;
const skip = existsSync(python) ? false : "needs the Python environment of this repository (uv sync)";
const HOST: Host = { repo: "GenerativeFinance/model", build: "0".repeat(40), reservedMachineMs: 10, reservedHostedMicrousd: 0, hostedApproval: null };
const reason = (wanted: string) => (e: unknown): boolean => e instanceof SignalError && e.reason === wanted;

interface Step { commands: readonly Command[]; evidence?: Record<string, unknown>; may_halt?: boolean; wait?: number }
function ledger(steps: readonly Step[], ask: readonly object[] = [], release = true): any {
  const done = spawnSync(python, ["-B", fileURLToPath(new URL("./ledger_peer.py", import.meta.url))], { input: JSON.stringify({ steps, ask, release }), encoding: "utf8", cwd: root });
  assert.equal(done.status, 0, done.stderr);
  return JSON.parse(done.stdout);
}
const step = (attempt: Attempt, key = "1", host = HOST): Step & { run: string } => {
  const { commands, evidence } = toLedger(attempt, host, key);
  return { commands, evidence: evidence ? { [digest(evidence)]: evidence } : {}, run: (commands[0] as Extract<Command, { op: "start" }>).run_id };
};
const A = "a".repeat(64), B = "b".repeat(64);
const attempt = (change: Partial<Attempt> = {}): Attempt => ({
  source: "financial_job", task: "task-1", role: "financial:backtest", model: "demo-model@1.0.0", inputs: { x: 1 }, stages: [{ stage: "unit-0", digest: A }, { stage: "unit-1", digest: B }],
  resumable: true, outcome: "lost", failure: "interrupted", reason: "process_lost", calls: 2, usage: UNMEASURED, evidence: [A], escalate: true, ...change,
});
const ask = (a: Attempt) => ({ task_id: a.task, role: a.role, binding: digest(a.inputs) });

test("the real ledger takes an attempt once, and a second delivery changes nothing", { skip }, () => {
  const one = step(attempt({ outcome: "succeeded", failure: null }));
  const answer = ledger([one, one]);
  assert.deepEqual(answer.answers, [["applied", "applied", "applied", "applied", "applied"], ["known", "known", "known", "known", "known"]]);
  assert.deepEqual([answer.outcomes[one.run], answer.integrations], ["succeeded", ["mock"]]);
  const all = answer.scorecard.rows.find((r: { dimension: string }) => r.dimension === "all");
  assert.deepEqual([all.attempts, all.machine_ms], [1, { known: 0, missing: 1 }]);
});

test("a delivery that stopped half way is completed, and a different one is refused", { skip }, () => {
  const whole = step(attempt()), half = { ...whole, commands: whole.commands.slice(0, 3) };
  assert.deepEqual(ledger([half, whole]).answers[1], ["known", "known", "known", "applied", "applied", "applied"]);
  const other = { ...whole, commands: whole.commands.map((c) => (c.op === "checkpoint" && c.stage === "unit-1" ? { ...c, state_digest: A } : c)) };
  assert.equal(ledger([whole, other]).answers[1], "attempt_closed");
  assert.equal(ledger([half, other]).answers[1], "event_invalid");
  const start = whole.commands[0] as Extract<Command, { op: "start" }>;
  assert.equal(ledger([half, { commands: [{ ...start, about: { ...start.about, role: "other" } }] }]).answers[1], "event_invalid");
  assert.equal(ledger([{ commands: whole.commands.slice(1) }]).answers[0], "attempt_unknown");
});

test("the ledger offers the last real stage only after an interruption that allows it", { skip }, () => {
  const cases = [attempt(), attempt({ task: "task-2", resumable: false }), attempt({ task: "task-3", outcome: "failed" }), attempt({ task: "task-4", stages: [] })];
  const found = ledger(cases.map((a) => step(a)), [...cases.map(ask), { ...ask(attempt()), binding: A }]);
  assert.deepEqual(found.resume[0], { stage: "unit-1", state_digest: B });
  for (const point of [found.resume[1], found.resume[3]]) assert.equal(point.stage, "connector_evidence");
  assert.deepEqual([found.resume[2], found.resume[4]], [null, null]);
});

test("the ledger's own limits and halts decide", { skip }, () => {
  const tries = ["1", "2", "3", "4"].map((key) => step(attempt(), key));
  assert.equal(ledger(tries).answers[3], "attempt_limit_reached");
  assert.equal(ledger([step(attempt({ usage: { ...UNMEASURED, hosted_microusd: 5 } }), "1", { ...HOST, reservedHostedMicrousd: 5 })]).answers[0], "hosted_use_not_approved");
  const halted = ledger([{ commands: [haltCommand("cost")], may_halt: true }, step(attempt())]);
  assert.deepEqual(halted.answers, [["applied"], "not_ready"]);
  assert.notEqual(halted.health.mode, "ready");
  assert.equal(ledger([{ commands: [haltCommand("operator")] }, step(attempt())]).answers[0], "event_invalid");
  const fresh = ledger([step(attempt())], [], false);
  assert.deepEqual([fresh.before, fresh.answers[0]], ["read_only", "not_ready"]);
});

test("a changed evidence document and an unknown field are refused before anything is written", { skip }, () => {
  const one = step(attempt()), [name] = Object.keys(one.evidence ?? {});
  const answer = ledger([{ ...one, evidence: { [name ?? ""]: { calls: 0 } } }, { commands: [{ ...one.commands[0], note: "x" } as never] }]);
  assert.deepEqual([answer.answers, answer.outcomes], [["event_invalid", "event_invalid"], {}]);
});

test("every attempt of the development scenarios is accepted by the real ledger", { skip }, async () => {
  const steps = [];
  for (const s of generateSet("A").scenarios) for (const [i, a] of (await runScenario(s)).attempts.entries()) steps.push(step(a, String(i)));
  assert.ok(steps.length > 150);
  const answer = ledger(steps);
  assert.deepEqual(answer.answers.filter((a: unknown) => !Array.isArray(a)), []);
  assert.equal(answer.health.mode, "ready");
});

test("halt causes keep their meaning", () => {
  assert.deepEqual((["operator", "cost", "lease_lost", "ledger", "false_action"] as const).map((c) => (haltCommand(c) as { cause: string }).cause), ["operator", "limit", "stale_worker", "integrity", "integrity"]);
});

test("names, digests and contradictions are refused", () => {
  const bad = (change: Partial<Attempt>, wanted: string): void => { assert.throws(() => toLedger(attempt(change), HOST, "1"), reason(wanted)); };
  bad({ task: "a task" }, "ledger_name_malformed"); bad({ stages: [{ stage: "unit-0", digest: "x" }] }, "ledger_digest_malformed"); bad({ evidence: ["x"] }, "ledger_digest_malformed");
  bad({ stages: [{ stage: "connector_evidence", digest: A }] }, "stage_reserved"); bad({ outcome: "succeeded" }, "outcome_contradicts_failure"); bad({ failure: null }, "outcome_contradicts_failure");
  bad({ outcome: null }, "outcome_contradicts_failure"); bad({ reason: "Free text" }, "reason_malformed");
  assert.throws(() => toLedger(attempt(), { ...HOST, build: "main" }, "1"), reason("ledger_digest_malformed"));
  assert.throws(() => toLedger(attempt({ calls: -1 }), HOST, "1"));
  const open = toLedger(attempt({ outcome: null, failure: null }), HOST, "1");
  assert.deepEqual([open.evidence, open.commands.map((c) => c.op)], [null, ["start", "checkpoint", "checkpoint"]]);
});

const audit = (change: Partial<AuditRecord> = {}): AuditRecord => ({
  phase: "decision", at: "2026-01-01T00:00:00Z", requestId: "request-1", tool: "cf_metrics", actor: "agent-a", project: "demo-gefi", env: "dev", decision: "allow", outcome: "started", reason: null,
  operations: ["graphql.workers.invocations"], targets: ["ref-a"], policyRevision: "p1", authorizationRef: null, approvalRef: null, planDigest: null, requestDigest: A, responseDigest: null, costUnits: 0, integration: "mock", ...change,
});
test("a tool call counts its calls, and a missing outcome is lost and not a success", () => {
  const outcome = (change: Partial<AuditRecord>): Attempt => fromToolCall(audit(), audit({ phase: "outcome", costUnits: 3, ...change }), "task-1");
  const got = (["ok", "partial", "denied", "timeout", "unknown_effect", "unavailable", "rate_limited"] as const).map((o) => { const a = outcome({ outcome: o }); return [a.outcome, a.failure, a.calls]; });
  assert.deepEqual(got, [["succeeded", null, 3], ["failed", "partial_result", 3], ["refused", "refused", 3], ["timed_out", "timed_out", 3], ["lost", "effect_unknown", 3], ["failed", "unavailable", 3], ["failed", "limit_reached", 3]]);
  assert.equal(outcome({ outcome: "denied", reason: "scope_revoked" }).failure, "permission_withdrawn");
  const lost = fromToolCall(audit(), null, "task-1");
  assert.deepEqual([lost.outcome, lost.reason, lost.calls, lost.escalate], ["lost", "outcome_record_missing", null, true]);
  assert.throws(() => outcome({ outcome: "ok", requestId: "request-2" }), reason("audit_records_do_not_match"));
  for (const change of [{ tool: "cf_health" }, { requestDigest: B }, { phase: "decision" }] as const) assert.throws(() => outcome({ outcome: "ok", ...change }), reason("audit_records_do_not_match"));
  assert.throws(() => outcome({ outcome: "started" }), reason("audit_records_do_not_match"));
  assert.throws(() => fromToolCall(audit({ tool: null }), null, "t"), reason("audit_record_incomplete"));
});

test("a receipt of the engine is read only unchanged", () => {
  const make = (result: Receipt["result"], why: string): Receipt => { const body = { id: "r1", request: "0", at: 1, runbook: "retry_inventory_read", target: "worker-a", mode: "shadow", decision: null, result, reason: why, fence: null, calls: 1, escalate: false } as const; return { ...body, digest: digest(body) }; };
  const read = (result: Receipt["result"], why: string): unknown[] => { const a = fromAutomation(make(result, why), "t"); return [a.outcome, a.failure]; };
  assert.deepEqual(read("started", "about_to_run"), ["lost", "effect_unknown"]);
  assert.deepEqual([read("would_run", "shadow"), read("refused", "budget_exhausted"), read("refused", "halted_cost"), read("refused", "cooldown"), read("unconfirmed", "verifier")],
    [["succeeded", null], ["refused", "limit_reached"], ["refused", "halted"], ["refused", "refused"], ["failed", "not_verified"]]);
  assert.throws(() => fromAutomation({ ...make("failed", "x"), result: "succeeded" }, "t"), reason("receipt_altered"));
});

test("release jobs keep their own journal, and only their end and proof are handed over", () => {
  const run = (prepare: (w: ReleaseWorld) => void, approve = true): Attempt => {
    const w = new ReleaseWorld(), plan = w.plan(w.releaseOf([10, 100]));
    prepare(w);
    if (approve) w.run(plan, w.approve(plan)); else w.run(plan);
    return fromRelease(w.journal.read(plan.planDigest), "release-1");
  };
  const good = run(() => undefined), waiting = run(() => undefined, false), lost = run((w) => { w.cloud.faults.set(1, "lost_before"); w.cloud.after.set(1, () => { w.cloud.readsFail = true; }); });
  assert.deepEqual([good.outcome, good.stages.length, good.resumable, good.calls], ["succeeded", 6, false, null]);
  assert.deepEqual([waiting.outcome, waiting.failure, waiting.escalate, good.escalate, lost.escalate], [null, null, false, false, true]);
  assert.equal(run((w) => { w.cloud.faults.set(1, "rejected"); }).outcome, "failed");
  assert.notEqual(lost.outcome, "succeeded");
  const refused = run((w) => { w.policy = { ...w.policy, enabled: [] }; });
  assert.deepEqual([refused.outcome, refused.failure, refused.stages.length], ["refused", "refused", 0]);
  assert.throws(() => fromRelease([], "t"), reason("release_without_receipts"));
});
