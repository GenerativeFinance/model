// The phases of issue #48 in order. Every record is invented, and the ones that say `live` stay inside this test.
// `node tests/F/phases.test.ts --write` makes the cases that Python reads too.
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { test } from 'node:test';
import { GATES, principal, type Gate } from '../../evaluation/gates.ts';
import { advance, CRITERIA, ORDER, recordDigest, reviewDigest, type EvidenceRecord, type PhaseBody, type PhaseRecord, type Question } from '../../evaluation/phases.ts';

const file = new URL('../../evaluation/phases.json', import.meta.url);
const sha = (n: number): string => n.toString(16).padStart(64, '0');
const day = (n: number): string => new Date(Date.UTC(2026, 0, n)).toISOString().replace('.000Z', 'Z');
const environments = Object.fromEntries(ORDER.map((gate) => [gate, gate === 'development' ? 'lab' : 'canary'])) as Record<Gate, string>;
const question: Question = { candidate: sha(1), project: 'project-1', environments, criteria: CRITERIA, evaluators: ['a'.repeat(40)], now: day(200) };

const evidence = (at: number): EvidenceRecord[] => GATES[ORDER[at]!].map((r, n) => {
  // The two windows of the last phase follow each other. The rest may share the days of its phase.
  const start = 1 + at * 20 + (r.id === 'shadow_window_two' ? 5 : 0);
  return { requirement: r.id, integration: 'live', cases: r.cases, good: r.cases, criticalMisses: r.critical ? 0 : null, set: sha(1000 + at * 100 + n), from: day(start), until: day(start + 5), source: `run ${r.id}`, producedBy: 'Builder' };
});
type Edit = Partial<Record<Gate, { body?: (b: PhaseBody) => void; reviews?: (r: PhaseRecord['reviews']) => void }>>;
/** A complete history, in which every record is reviewed after its change. So a change alone never explains a refusal. */
function history(upTo: number = ORDER.length, edit: Edit = {}): PhaseRecord[] {
  const out: PhaseRecord[] = [];
  let after: string | null = null;
  for (const [at, gate] of ORDER.slice(0, upTo).entries()) {
    const body: PhaseBody = { contract: 'cf.qualification.phase.v1', gate, candidate: sha(1), project: 'project-1', environment: environments[gate], criteria: CRITERIA, evaluator: 'a'.repeat(40), after, validFrom: day(1), validUntil: day(300), evidence: evidence(at) };
    edit[gate]?.body?.(body);
    const id = recordDigest(body);
    const reviews: PhaseRecord['reviews'] = [{ record: id, reviewer: 'owner', reviewerKind: 'human', decision: 'accept', reviewedAt: day(12 + at * 20), expiresAt: day(290) }];
    edit[gate]?.reviews?.(reviews);
    out.push({ body, reviews });
    after = id;
  }
  return out;
}
const first = (change: Partial<EvidenceRecord>) => (b: PhaseBody) => { Object.assign(b.evidence[0]!, change); };

interface Case { name: string; question?: Partial<Question>; records: unknown[]; reached: Gate | null; problem?: [Gate, string] }
const CASES: Case[] = [
  { name: 'a whole reviewed history', records: history(), reached: 'bounded_autonomy' },
  { name: 'nothing', records: [], reached: null, problem: ['read_only', 'no_record'] },
  { name: 'the first two phases', records: history(2), reached: 'development', problem: ['security', 'no_record'] },
  { name: 'reviews arrived without a verified register', question: { trustedReviews: [] }, records: history(), reached: null, problem: ['read_only', 'review_unusable'] },
  { name: 'a previously trusted review is withdrawn', question: { withdrawn: [reviewDigest(history()[0]!.reviews[0]!)] }, records: history(), reached: null, problem: ['read_only', 'review_unusable'] },
  ...ORDER.slice(0, 4).map((gate, at): Case => ({ name: `${gate} is skipped`, records: history().filter((r) => r.body.gate !== gate), reached: ORDER[at - 1] ?? null, problem: [ORDER[at + 1]!, 'predecessor_missing_or_changed'] })),
  { name: 'mock evidence', records: history(5, { development: { body: first({ integration: 'mock' }) } }), reached: 'read_only', problem: ['development', 'requirement_mock_only'] },
  { name: 'the producer reviews, in other letters', records: history(5, { read_only: { reviews: (r) => { r[0]!.reviewer = 'BUILDER'; } } }), reached: null, problem: ['read_only', 'review_unusable'] },
  { name: 'an agent reviews', records: history(5, { security: { reviews: (r) => { r[0]!.reviewerKind = 'agent'; } } }), reached: 'development', problem: ['security', 'review_unusable'] },
  { name: 'no review', records: history(5, { security: { reviews: (r) => { r.length = 0; } } }), reached: 'development', problem: ['security', 'review_none'] },
  { name: 'one rejection beside an acceptance', records: history(5, { security: { reviews: (r) => { r.push({ ...r[0]!, reviewer: 'second', decision: 'reject' }); } } }), reached: 'development', problem: ['security', 'review_rejected'] },
  { name: 'a review of an earlier form of the record', records: history(5, { security: { reviews: (r) => { r[0]!.record = sha(9); } } }), reached: 'development', problem: ['security', 'review_unusable'] },
  { name: 'a review from before the evidence', records: history(1, { read_only: { reviews: (r) => { r[0]!.reviewedAt = day(3); } } }), reached: null, problem: ['read_only', 'review_unusable'] },
  { name: 'a review that has ended', records: history(5, { read_only: { reviews: (r) => { r[0]!.expiresAt = day(199); } } }), reached: null, problem: ['read_only', 'review_unusable'] },
  { name: 'evidence that is changed after its review', records: history().map((r, at) => (at === 1 ? { ...r, body: { ...r.body, evidence: r.body.evidence.map((e, n) => (n ? e : { ...e, set: sha(7) })) } } : r)), reached: 'read_only', problem: ['security', 'predecessor_missing_or_changed'] },
  { name: 'one good case too few for recall', records: history(3, { security: { body: first({ good: 47 }) } }), reached: 'development', problem: ['security', 'requirement_failed'] },
  { name: 'recall at its edge', records: history(3, { security: { body: first({ cases: 100, good: 95 }) } }), reached: 'security' },
  { name: 'critical misses that nobody counted', records: history(3, { security: { body: first({ criticalMisses: null }) } }), reached: 'development', problem: ['security', 'requirement_incomplete'] },
  { name: 'one critical miss', records: history(3, { security: { body: first({ criticalMisses: 1 }) } }), reached: 'development', problem: ['security', 'requirement_failed'] },
  { name: 'one case too few', records: history(1, { read_only: { body: first({ cases: 99, good: 99 }) } }), reached: null, problem: ['read_only', 'requirement_incomplete'] },
  { name: 'a requirement without evidence', records: history(1, { read_only: { body: (b) => { b.evidence.pop(); } } }), reached: null, problem: ['read_only', 'requirement_not_run'] },
  { name: 'the same evidence twice', records: history(1, { read_only: { body: (b) => { b.evidence.push(structuredClone(b.evidence[0]!)); } } }), reached: null, problem: ['read_only', 'duplicate_evidence'] },
  { name: 'one set of cases as both windows', records: history(5, { bounded_autonomy: { body: (b) => { b.evidence[1]!.set = b.evidence[0]!.set; } } }), reached: 'supervised_production', problem: ['bounded_autonomy', 'windows_share_their_cases'] },
  { name: 'windows that overlap', records: history(5, { bounded_autonomy: { body: (b) => { b.evidence[1]!.from = day(84); } } }), reached: 'supervised_production', problem: ['bounded_autonomy', 'windows_overlap'] },
  { name: 'work before the phase before was accepted', records: history(2, { development: { body: first({ from: day(11) }) } }), reached: 'read_only', problem: ['development', 'began_before_predecessor_was_accepted'] },
  { name: 'the first record is withdrawn', records: history(), question: { withdrawn: [recordDigest(history()[0]!.body)] }, reached: null, problem: ['read_only', 'withdrawn'] },
  { name: 'one evidence set is withdrawn', records: history(), question: { withdrawn: [sha(1201)] }, reached: 'development', problem: ['security', 'withdrawn'] },
  { name: 'the validity has ended', records: history(5, { development: { body: (b) => { b.validUntil = day(200); } } }), reached: 'read_only', problem: ['development', 'outside_validity'] },
  { name: 'another candidate', records: history(5, { development: { body: (b) => { b.candidate = sha(2); } } }), reached: 'read_only', problem: ['development', 'other_candidate'] },
  { name: 'another project', records: history(5, { development: { body: (b) => { b.project = 'project-2'; } } }), reached: 'read_only', problem: ['development', 'other_project'] },
  { name: 'another environment', records: history(5, { development: { body: (b) => { b.environment = 'canary'; } } }), reached: 'read_only', problem: ['development', 'other_environment'] },
  { name: 'evaluation code that nobody trusts now', records: history(), question: { evaluators: [] }, reached: null, problem: ['read_only', 'evaluator_not_trusted'] },
  { name: 'two records for one phase', records: [...history(), ...history(1, { read_only: { body: (b) => { b.validUntil = day(299); } } })], reached: null, problem: ['read_only', 'several_records'] },
  { name: 'the same record twice', records: [...history(1), ...history(1)], reached: 'read_only' },
];
const trusted = (records: readonly PhaseRecord[]) => records.flatMap((r) => r.reviews.map(reviewDigest));
// Only this fixture owns the in-memory review register. Documents supplied by a caller cannot populate it.
const ask = (c: Case) => advance({ ...question, trustedReviews: trusted(c.records as PhaseRecord[]), ...c.question }, c.records);

for (const c of CASES) {
  test(`phases: ${c.name}`, () => {
    const found = ask(c);
    assert.equal(found.reached, c.reached);
    assert.equal(found.authorizes, false);
    if (c.problem) assert.ok(found.phases.find((p) => p.gate === c.problem![0])!.problems.includes(c.problem[1]), JSON.stringify(found.phases.map((p) => p.problems)));
    const at = c.reached ? ORDER.indexOf(c.reached) : -1;
    assert.deepEqual(found.phases.map((p) => p.complete), ORDER.map((_, n) => n <= at), 'no phase after an open one is complete');
  });
}

test('a document that does not parse stops the whole answer', () => {
  const edits: ((r: any) => void)[] = [
    (r) => { r.approved = true; }, (r) => { r.body.evidence[0].integration = 'real'; }, (r) => { delete r.body.evidence[0].criticalMisses; }, (r) => { r.body.evidence[0].cases = 1.5; },
    (r) => { r.body.evidence[0].cases = 1e9; }, (r) => { r.body.evidence[0].good = 101; }, (r) => { r.body.evidence[0].source = ' '; }, (r) => { r.body.evidence[0].producedBy = ''; }, (r) => { r.body.evidence[0].from = '2026-02-30T00:00:00Z'; },
    (r) => { r.body.validFrom = day(400); }, (r) => { r.reviews[0].decision = 'maybe'; }, (r) => { r.reviews[0].reviewerKind = 'robot'; }, (r) => { r.body.gate = 'later'; }];
  for (const edit of edits) {
    const extra = structuredClone(history(1)[0]!);
    edit(extra);
    const found = advance(question, [...history(), extra]);
    assert.deepEqual([found.reached, found.problems], [null, ['unreadable_record']], String(edit));
  }
  assert.equal(advance({ ...question, criteria: sha(3) }, history()).reached, null);
  assert.equal(advance({ ...question, withdrawn: [question.candidate] }, history()).reached, null);
  assert.throws(() => advance({ ...question, now: 'today' }, []));
});

test('a self-contained report or an edited human review cannot advance a phase', () => {
  const records = history();
  assert.equal(advance(question, records).reached, null);
  const trust = trusted(records);
  const firstReview = records[0]!.reviews[0]!;
  assert.equal(advance({ ...question, trustedReviews: trust, withdrawn: [reviewDigest(firstReview)] }, records).reached, null);
  firstReview.reviewer = 'other-owner';
  assert.equal(advance({ ...question, trustedReviews: trust }, records).reached, null);
});

test('a later phase inherits the validity of the whole approved prefix', () => {
  const records = history(3, { read_only: { reviews: (r) => { r[0]!.expiresAt = day(250); } } });
  const answered = advance({ ...question, trustedReviews: trusted(records) }, records);
  assert.equal(answered.reached, 'security');
  assert.equal(answered.phases[2]?.until, day(250));
});

test('the order of records, evidence and reviews makes no difference, and 1,000 records are cheap', () => {
  const plain = JSON.stringify(ask(CASES[0]!));
  const turned = history().reverse().map((r) => ({ reviews: [...r.reviews].reverse(), body: { ...r.body, evidence: [...r.body.evidence].reverse() } }));
  assert.equal(JSON.stringify(advance({ ...question, trustedReviews: trusted(turned) }, turned)), plain);
  const many = history(1, { read_only: { body: (b) => { b.evidence = Array.from({ length: 1000 }, (_, n) => ({ ...b.evidence[n % 6]!, set: sha(5000 + n) })); } } });
  const start = performance.now();
  assert.equal(advance({ ...question, trustedReviews: trusted(many) }, many).reached, 'read_only');
  const spent = performance.now() - start;
  console.log(`1,000 evidence records: ${spent.toFixed(1)} ms`);
  assert.ok(spent < 2000);
});

const shared = () => ({
  note: 'Invented. Read by TypeScript and Python. Made by tests/F/phases.test.ts --write',
  principals: ['Owner', 'a.b@c', '', 'has space', 'ß', 'İ', 'x\n'].map((id) => ({ id, canonical: principal(id) })),
  records: history(2).map((r) => ({ body: r.body, digest: recordDigest(r.body) })),
  cases: CASES.map((c) => { const { phases, reached, problems } = ask(c); return { name: c.name, reached, report: { contract: 'cf.qualification.phases.v1', candidate: question.candidate, project: question.project, criteria: CRITERIA, asked: question.now, reached, problems, phases, authorizes: false } }; }),
});
if (process.argv.includes('--write')) writeFileSync(file, `${JSON.stringify(shared())}\n`);
else test('the shared cases are what this code makes', () => assert.deepEqual(JSON.parse(readFileSync(file, 'utf8')), JSON.parse(JSON.stringify(shared()))));
