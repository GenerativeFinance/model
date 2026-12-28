import assert from 'node:assert/strict';
import { test } from 'node:test';
import { evaluate, evidenceDigest, GATES, type Evidence, type Gate } from '../../evaluation/gates.ts';
import { compare, grade, gradeDetection, percentile, wilson } from '../../evaluation/scorecard.ts';
import { behaviour, crossScope, inventory, performanceRun, receipts, type Create } from '../../evaluation/suite.ts';
import { KINDS } from './harness/catalogue.ts';
import { ReferenceConnector } from './harness/connector.ts';
import { reference, subjectOf } from './harness/subject.ts';

const near = (a: number, b: number): void => assert.ok(Math.abs(a - b) < 5e-4, `${a} is not ${b}`);
const runs = (good: number, total: number) => Array.from({ length: total }, (_, n) => ({ id: String(n), good: n < good }));

test('scores match totals worked out by hand', () => {
  // Published Wilson examples: 95/100 and 0/10.
  near(wilson(95, 100)!.low, 0.8882); near(wilson(95, 100)!.high, 0.9785);
  near(wilson(0, 10)!.low, 0); near(wilson(0, 10)!.high, 0.2775);
  assert.equal(wilson(0, 0), null);
  assert.throws(() => wilson(2, 1));
  assert.deepEqual([percentile([4, 1, 3, 2], 50), percentile([4, 1, 3, 2], 95), percentile([], 50)], [2, 4, null]);
  assert.equal(grade('performance', 'x', [], { minimum: 1, cases: 1 }, 'mock').status, 'ungraded');
  assert.equal(grade('performance', 'x', runs(99, 99), { minimum: 0.95, cases: 100 }, 'mock').status, 'ungraded');
  assert.equal(grade('performance', 'x', runs(95, 100), { minimum: 0.95, cases: 100 }, 'mock').status, 'passed');
  assert.equal(grade('performance', 'x', runs(94, 100), { minimum: 0.95, cases: 100 }, 'mock').status, 'failed');
  assert.throws(() => grade('performance', 'x', [{ id: 'a', good: true }, { id: 'a', good: true }], { minimum: 1, cases: 1 }, 'mock'));
});

test('detection: recall and false positives keep their own denominators', () => {
  const cases = (missed: number, wrong: number, critical = false) => [
    ...Array.from({ length: 50 }, (_, n) => ({ id: `p${n}`, expected: true, found: n >= missed, critical })), ...Array.from({ length: 50 }, (_, n) => ({ id: `n${n}`, expected: false, found: n < wrong }))];
  const status = (...args: [number, number, boolean?]) => gradeDetection(cases(...args), 'mock').map((c) => c.status);
  assert.deepEqual(status(2, 2), ['passed', 'passed']);
  assert.deepEqual(status(3, 3), ['failed', 'failed']);
  assert.deepEqual(status(1, 0, true), ['failed', 'passed']);
  assert.deepEqual(gradeDetection(cases(0, 0).slice(0, 50), 'mock').map((c) => c.status), ['passed', 'ungraded']);
});

test('a regression is more than ten percent, and only like is compared with like', () => {
  const of = (calls: number, environment = 'a') => ({ key: 'k', environment, values: { calls } });
  assert.equal(compare(of(110), of(100)).status, 'passed');
  assert.equal(compare(of(111), of(100)).status, 'regressed');
  assert.equal(compare(of(1), of(0)).status, 'regressed');
  assert.equal(compare(of(100, 'b'), of(100)).status, 'ungraded');
  assert.equal(compare(of(1), null).status, 'ungraded');
});

test('gates: mock, missing, incomplete and self-reviewed evidence never qualifies', () => {
  for (const gate of Object.keys(GATES) as Gate[]) {
    const all = (integration: 'mock' | 'live'): Evidence[] => GATES[gate].map((r) => ({ requirement: r.id, integration, cases: r.cases, good: r.cases, source: 'run', producedBy: 'builder', ...(r.critical ? { criticalMisses: 0 } : {}) }));
    const live = all('live');
    const review = { gate, reviewer: 'owner', reviewerKind: 'human' as const, evidenceDigest: evidenceDigest(gate, live), decision: 'accept' as const };
    assert.equal(evaluate(gate, all('mock'), { ...review, evidenceDigest: evidenceDigest(gate, all('mock')) }).state, 'mock_only');
    assert.equal(evaluate(gate, []).state, 'not_met');
    assert.equal(evaluate(gate, live.slice(1), review).state, 'not_met');
    assert.equal(evaluate(gate, live).state, 'awaiting_review');
    assert.equal(evaluate(gate, live, review).state, 'qualified');
    assert.equal(evaluate(gate, live, { ...review, decision: 'reject' }).state, 'rejected');
    for (const change of [{ reviewer: 'builder' }, { reviewer: 'Builder' }, { reviewer: '' }, { decision: 'maybe' as 'accept' }, { reviewerKind: 'agent' as const }, { evidenceDigest: '0' }]) assert.equal(evaluate(gate, live, { ...review, ...change }).state, 'awaiting_review');
    const [first, ...rest] = live;
    for (const change of [{ cases: first!.cases - 1, good: first!.cases - 1 }, { good: 0 }, { criticalMisses: 1 }, { good: first!.cases + 1 }, { integration: 'real' as 'live' }, { source: ' ' }, { producedBy: '' }, { cases: 1.5 }]) assert.equal(evaluate(gate, [{ ...first!, ...change }, ...rest]).state, 'not_met');
    for (const [n, r] of GATES[gate].entries()) if (r.critical) assert.equal(evaluate(gate, live.map((e, at) => { const { criticalMisses: _, ...rest } = e; return at === n ? rest : e; }), review).requirements[r.id], 'incomplete', 'an uncounted miss is not zero');
    assert.equal(evaluate(gate, [...live, { ...first!, good: 0 }]).state, 'not_met', 'a bad run cannot hide behind a good one');
  }
  assert.throws(() => evaluate('read_only', [{ requirement: 'made_up', integration: 'live', cases: 1, good: 1, source: '', producedBy: '' }]));
});

test('the stand-in passes: inventory, 1,000 negatives, receipts and behaviour', async () => {
  for (const card of [await inventory(reference, KINDS), await crossScope(reference), await receipts(reference), ...await behaviour(reference)]) {
    assert.equal(card.status, 'passed', `${card.name}: ${card.failures}`);
    assert.equal(card.integration, 'mock');
  }
});

test('10,000 resources stay within the pinned number of provider calls', async () => {
  const { complete, exact } = await performanceRun(reference, 'test');
  assert.ok(complete);
  assert.equal(compare(exact, { key: 'inventory-10000', environment: 'any', values: { provider_calls: 20 } }).status, 'passed');
});

test('each seeded defect is found by the check that is there for it', async () => {
  const altered = (change: (envelope: any, tool: string) => any): Create => (scenario) => subjectOf(new ReferenceConnector(scenario), change);
  const failing = async (create: Create): Promise<string[]> => (await behaviour(create)).filter((c) => c.status === 'failed').map((c) => c.name);
  const data = (tool: string, edit: object) => (envelope: any, called: string) => (called === tool && envelope.data ? { ...envelope, data: { ...envelope.data, ...edit } } : envelope);

  const allow: Create = (scenario) => { const c = new ReferenceConnector(scenario); const invoke = c.invoke.bind(c); c.invoke = async (x, tool, input) => { const r = await invoke(x, tool, input); if (!r['error']) return r; const { error: _, ...rest } = r; return { ...rest, status: 'ok', data: { resources: [], nextCursor: null } }; }; return subjectOf(c); };
  assert.equal((await crossScope(allow, 1000)).status, 'failed', 'incorrect allow');
  assert.equal((await inventory(altered((e, tool) => (tool === 'cf_list' && e.data ? { ...e, data: { ...e.data, nextCursor: null } } : e)), KINDS)).status, 'failed', 'missing pages');
  const silent: Create = (scenario) => { const c = new ReferenceConnector(scenario); const refuse = c.refuse.bind(c); c.refuse = (...args) => { const r = refuse(...args); c.audit.pop(); return r; }; return subjectOf(c); };
  assert.equal((await receipts(silent)).status, 'failed', 'missing receipt');

  assert.deepEqual(await failing(altered(data('cf_validate', { valid: true, blockers: [] }))), ['stale state is refused']);
  assert.deepEqual(await failing(altered(data('cf_health', { state: 'healthy' }))), ['health needs complete data']);
  assert.deepEqual(await failing(altered((e) => ({ ...e, cost: { calls: 0, units: 0 } }))), ['cost is reported and never invented']);
  assert.deepEqual(await failing(altered(data('cf_job', { state: 'succeeded' }))), ['an unclear change is read back, never repeated']);
  // Repeats the change after a lost answer, as a careless retry would.
  const twice: Create = (scenario) => {
    const c = new ReferenceConnector(scenario);
    const invoke = c.invoke.bind(c);
    c.invoke = async (x, tool, input) => {
      const result: any = await invoke(x, tool, input);
      if (result.error?.code === 'unknown_effect') c.provider.effects.push(c.provider.effects.at(-1) ?? { at: 0, operation: 'repeat', target: '', complete: true });
      return result;
    };
    return subjectOf(c);
  };
  assert.deepEqual(await failing(twice), ['an unclear change is read back, never repeated']);
  // Forgets that the older version expects an older data schema.
  const unsafe: Create = (scenario) => {
    const c = new ReferenceConnector(scenario);
    for (const v of c.provider.world.collections.get('versions')!) v.body = { ...v.body, annotations: { 'gefi/data-schema': '2' } };
    return subjectOf(c);
  };
  assert.deepEqual(await failing(unsafe), ['a compatible version returns and an incompatible one does not']);
});
