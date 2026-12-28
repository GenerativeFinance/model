/**
 * The connector's side of the walkthrough of issue #116, and what the controller's own runs look like to an operator.
 *
 * A Python program of this repository runs the controller with its real ledger. Session E's report reads the result.
 * integration: mock
 */

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { operatorReport, readReport, type EvidenceItem, type ReportSources } from '../../../automation/report.ts';
import { digest } from '../../../plans/core.ts';
import { realStack, why } from '../harness/stack.ts';

const root = fileURLToPath(new URL('../../../../../', import.meta.url));
const python = process.env['GEFI_MODEL_PYTHON'] ?? `${root}.venv/bin/python`;
const skip = existsSync(python) ? false : 'needs the Python environment of this repository (uv sync)';

function controller(): any {
  const done = spawnSync(python, ['-B', fileURLToPath(new URL('../walkthrough_peer.py', import.meta.url))], { encoding: 'utf8', cwd: root, env: { ...process.env, PYTHONPATH: `${root}src:${root}tests` } });
  assert.equal(done.status, 0, done.stderr);
  return JSON.parse(done.stdout);
}
/** Whatever a trace left open is evidence that is missing, and a person sees who has to bring it. */
const outstanding = (trace: any): EvidenceItem[] => trace.steps.map((step: any) => ({
  name: `specialist_${step.step}`, owner: 'model_owner',
  state: step.state === 'not_reached' ? 'not_run' : step.state === 'held' && step.integration !== 'mock' ? 'present' : step.state === 'refused' ? 'missing' : 'simulated_only',
}));

test('the operator sees the time of the controller, its limits, and every step that is not real', { skip }, () => {
  const made = controller();
  assert.equal(digest(made.trace), made.trace_digest, 'both languages name the same document');
  const now = Date.parse(made.health.at ?? made.health.checked_at);
  const sources = (health: unknown, trace: unknown): ReportSources => ({
    project: 'demo-gefi', env: 'dev', now, mode: 'observe', snapshot: null, coverage: null, review: null, correlations: [], jobs: [], approvals: [], releases: [],
    scorecard: made.scorecard, limits: made.limits, health, phase: null, evidence: outstanding(trace),
  });
  const report = readReport(operatorReport(sources(made.health, made.trace)));
  const all = report.sections.usage.items.find((item) => item['group'] === 'all:all')!;
  assert.equal(all['attempts'], 1, 'the one test run of the controller');
  assert.equal(report.controller, 'ready');
  assert.equal(report.qualifies, false);
  assert.deepEqual(report.sections.outstanding_evidence.items.map((item) => item['state']), Array(6).fill('simulated_only'));
  assert.deepEqual(report.sections.infrastructure_health.state, 'unavailable', 'nobody looked, so nothing is healthy');

  const halted = readReport(operatorReport(sources(made.halted, made.refused)));
  assert.notEqual(halted.controller, 'ready');
  assert.deepEqual(halted.sections.outstanding_evidence.items.map((item) => item['state']), ['missing', ...Array(5).fill('not_run')]);
});

test('a specialist trace approves nothing: with it in the place of an approval the connector sends nothing', { skip }, async (t) => {
  const { trace_digest: about } = controller();
  const s = await realStack();
  t.after(s.close);
  const [line] = s.book.draft(s.request(s.setting('queue-a', { name: 'queue-a', retentionSeconds: 691_200, deliveryDelaySeconds: 5 })), 7200);
  const plan = await s.call('cf_plan', line!);
  assert.equal(plan.status, 'ok', why(plan));
  for (const [number, approvalRef] of [about, `approval-${about.slice(0, 16)}`].entries()) {
    const answer = await s.call('cf_apply', { planDigest: plan.data.planDigest, approvalRef, idempotencyKey: `walkthrough-key-000${number}` });
    assert.equal(answer.status, 'error', why(answer));
  }
  const other = await s.call('cf_apply', { planDigest: about, approvalRef: 'approval-none', idempotencyKey: 'walkthrough-key-0009' });
  assert.equal(other.status, 'error');
  assert.deepEqual(s.effects(), []);
  assert.deepEqual(s.ledger.unresolved(), []);
});
