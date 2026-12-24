/**
 * Run the acceptance suite against the stand-in connector and print scorecards and gate verdicts.
 *
 *     node evaluation/report.ts [--baseline=FILE]
 */

import { readFileSync } from 'node:fs';
import { arch, platform } from 'node:os';
import { KINDS } from '../tests/F/harness/catalogue.ts';
import { reference } from '../tests/F/harness/subject.ts';
import { blockNetwork } from '../simulator/offline.ts';
import { evaluate, GATES, type Evidence, type Gate } from './gates.ts';
import { compare, DIMENSIONS, type Card, type Measurement } from './scorecard.ts';
import { behaviour, crossScope, inventory, performanceRun, receipts } from './suite.ts';

const guard = blockNetwork();
const [stock, scope, audit, rest] = [await inventory(reference, KINDS), await crossScope(reference), await receipts(reference), await behaviour(reference)];
const cards: Card[] = [stock, scope, audit, ...rest];
const measured = await performanceRun(reference, `${platform()}-${arch()}-node${process.versions.node.split('.')[0]}`);
const file = process.argv.find((a) => a.startsWith('--baseline='))?.split('=')[1];
const baseline = file ? (JSON.parse(readFileSync(file, 'utf8')) as { exact: Measurement }) : null;
const proof = (requirement: string, card: Card): Evidence => ({ requirement, integration: card.integration, cases: card.cases, good: card.good, source: 'evaluation/report.ts', producedBy: 'session-f' });
const evidence: Partial<Record<Gate, Evidence[]>> = { read_only: [proof('inventory', stock), proof('cross_scope', scope), proof('receipts', audit)] };
const graded = new Set(cards.map((card) => card.dimension));
console.log(JSON.stringify({
  contract: 'cf.evaluation.report.v1', integration: 'mock', subject: 'tests/F/harness (stand-in for Sessions A to E)', network_attempts: guard.attempts.length, cards,
  efficiency: { ...compare(measured.exact, baseline?.exact ?? null), measured: measured.exact.values }, performance: { status: 'ungraded', reason: 'no pinned baseline for this machine', measured: measured.timed },
  not_run: DIMENSIONS.filter((d) => !graded.has(d) && d !== 'performance' && d !== 'api_efficiency'),
  gates: Object.fromEntries((Object.keys(GATES) as Gate[]).map((gate) => { const { state, requirements } = evaluate(gate, evidence[gate] ?? []); return [gate, { state, requirements }]; })),
}, null, 2));
