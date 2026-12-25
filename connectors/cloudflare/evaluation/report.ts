/**
 * Run the acceptance suite and print scorecards and gate verdicts.
 *
 *     node evaluation/report.ts [--subject=core] [--baseline=FILE]
 *
 * The default subject is the stand-in of the tests. `core` is Session A's connector, with Session E's handlers where
 * they are present. The behaviour checks need Session D's handlers, so they are `not_run` for it.
 */

import { readFileSync } from 'node:fs';
import { arch, platform } from 'node:os';
import { KINDS } from '../tests/F/harness/catalogue.ts';
import { core, CORE_KINDS, HELD_KINDS } from '../tests/F/harness/core-subject.ts';
import { reference } from '../tests/F/harness/subject.ts';
import { blockNetwork } from '../simulator/offline.ts';
import { evaluate, GATES, type Evidence, type Gate } from './gates.ts';
import { compare, DIMENSIONS, type Card, type Measurement } from './scorecard.ts';
import { behaviour, crossScope, inventory, performanceRun, receipts } from './suite.ts';

const guard = blockNetwork();
const real = process.argv.includes('--subject=core');
const [subject, kinds] = real ? [core, CORE_KINDS.filter((kind) => !HELD_KINDS.includes(kind))] : [reference, KINDS];
const [stock, scope, audit, rest] = [await inventory(subject, kinds), await crossScope(subject), await receipts(subject), real ? [] : await behaviour(subject)];
const cards: Card[] = [stock, scope, audit, ...rest];
const measured = await performanceRun(subject, `${platform()}-${arch()}-node${process.versions.node.split('.')[0]}`);
const file = process.argv.find((a) => a.startsWith('--baseline='))?.split('=')[1];
const baseline = file ? (JSON.parse(readFileSync(file, 'utf8')) as { exact: Measurement }) : null;
const proof = (requirement: string, card: Card): Evidence => ({ requirement, integration: card.integration, cases: card.cases, good: card.good, source: 'evaluation/report.ts', producedBy: 'session-f' });
const evidence: Partial<Record<Gate, Evidence[]>> = { read_only: [proof('inventory', stock), proof('cross_scope', scope), proof('receipts', audit)] };
const graded = new Set(cards.map((card) => card.dimension));
console.log(JSON.stringify({
  contract: 'cf.evaluation.report.v1', integration: 'mock', subject: real ? 'transport/invoke.ts (Session A) with the handlers of Sessions C and E' : 'tests/F/harness (stand-in for Sessions A to E)', network_attempts: guard.attempts.length, cards,
  efficiency: { ...compare(measured.exact, baseline?.exact ?? null), measured: measured.exact.values }, performance: { status: 'ungraded', reason: 'no pinned baseline for this machine', measured: measured.timed },
  not_run: DIMENSIONS.filter((d) => !graded.has(d) && d !== 'performance' && d !== 'api_efficiency'),
  gates: Object.fromEntries((Object.keys(GATES) as Gate[]).map((gate) => { const { state, requirements } = evaluate(gate, evidence[gate] ?? []); return [gate, { state, requirements }]; })),
}, null, 2));
