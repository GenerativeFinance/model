/** Compare qualification on identical synthetic evidence. Pass the Cloudflare directory of a baseline worktree. */
import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { GATES } from '../../evaluation/gates.ts';
import { advance, CRITERIA, recordDigest, reviewDigest, type PhaseBody, type PhaseRecord } from '../../evaluation/phases.ts';

const root = process.argv[2];
if (!root) throw new Error('Pass the baseline connectors/cloudflare directory');
const baseline: typeof import('../../evaluation/phases.ts') = await import(pathToFileURL(resolve(root, 'evaluation/phases.ts')).href);
const sha = (n: number): string => n.toString(16).padStart(64, '0');
const day = (n: number): string => `2026-01-${String(n).padStart(2, '0')}T00:00:00Z`;
const samples = 40;
const stats = (times: number[]) => {
  const sorted = times.sort((a, b) => a - b);
  const at = (p: number) => Number(sorted[Math.ceil(sorted.length * p) - 1]!.toFixed(3));
  return { p50: at(0.5), p95: at(0.95) };
};
const runs = [];
for (const count of [100, 1_000]) {
  const spec = GATES.read_only;
  const body: PhaseBody = {
    contract: 'cf.qualification.phase.v1', gate: 'read_only', candidate: sha(1), project: 'demo', environment: 'dev',
    criteria: CRITERIA, evaluator: '1'.repeat(40), after: null, validFrom: day(1), validUntil: day(30),
    evidence: Array.from({ length: count }, (_, n) => {
      const { id, cases } = spec[n % spec.length]!;
      return { requirement: id, integration: 'live', cases, good: cases, criticalMisses: null,
        set: sha(n + 10), source: `synthetic-${n}`, from: day(2), until: day(5), producedBy: 'fixture' };
    }),
  };
  assert.equal(recordDigest(body), baseline.recordDigest(body));
  const review = { record: recordDigest(body), reviewer: 'fixture-reviewer', reviewerKind: 'human', decision: 'accept', reviewedAt: day(6), expiresAt: day(20) } as const;
  const history: PhaseRecord[] = [{ body, reviews: [review] }];
  const question = { candidate: body.candidate, project: body.project, environments: { read_only: 'dev' }, criteria: CRITERIA,
    evaluators: [body.evaluator], trustedReviews: [reviewDigest(review)], now: day(7) };
  const versions = [baseline.advance, advance];
  const durations: [number[], number[]] = [[], []];
  for (let i = -5; i < samples; i += 1) {
    const outputs = [];
    for (const variant of i % 2 === 0 ? [0, 1] : [1, 0]) {
      const began = performance.now();
      const result = versions[variant]!(question, history);
      if (i >= 0) durations[variant]!.push(performance.now() - began);
      assert.equal(result.reached, 'read_only');
      assert.equal(result.authorizes, false);
      outputs.push(result);
    }
    assert.deepEqual(outputs[0], outputs[1]);
  }
  runs.push({ evidence_records: count, runs_each: samples, baseline_ms: stats(durations[0]), candidate_ms: stats(durations[1]) });
}
console.log(JSON.stringify({ integration: 'mock', node: process.version, runs }, null, 2));
