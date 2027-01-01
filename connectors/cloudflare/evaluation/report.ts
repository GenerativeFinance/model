/**
 * Run the acceptance suite and print scorecards and gate verdicts.
 *
 *     node evaluation/report.ts [--subject=core|stack] [--baseline=FILE] [--revision=FULL_SHA]
 *
 * `stack` is the full connector: Session B's policy and ledger and the handlers of Sessions A, C, D and E. `core` is Session
 * A's connector with a demo policy and every kind of resource; its behaviour checks are `not_run`. The default is the
 * stand-in of the tests, which shows that the suite itself works.
 */

import { readFileSync } from 'node:fs';
import { arch, platform } from 'node:os';
import { execFileSync } from 'node:child_process';
import { digest } from '../contracts/v1/canonical.ts';
import { KINDS } from '../tests/F/harness/catalogue.ts';
import { core, CORE_KINDS, HELD_KINDS } from '../tests/F/harness/core-subject.ts';
import { stackSubject } from '../tests/F/harness/stack-subject.ts';
import { reference } from '../tests/F/harness/subject.ts';
import { blockNetwork } from '../simulator/offline.ts';
import { evaluate, GATES, type Evidence, type Gate } from './gates.ts';
import { advance, CRITERIA } from './phases.ts';
import { offlineReadiness } from './readiness.ts';
import { compare, DIMENSIONS, type Card, type Measurement } from './scorecard.ts';
import { stackBehaviour } from './stack-suite.ts';
import { behaviour, crossScope, inventory, performanceRun, receipts } from './suite.ts';

const revision = process.argv.find((a) => a.startsWith('--revision='))?.slice('--revision='.length) ?? null;
let source: { revision: string; tree: string } | null = null;
if (revision !== null) {
  const cwd = new URL('../../../', import.meta.url);
  const git = (...args: string[]) => execFileSync('git', args, { cwd, encoding: 'utf8' }).trim();
  if (!/^[0-9a-f]{40}$/.test(revision) || git('rev-parse', 'HEAD') !== revision || git('status', '--porcelain')) {
    throw new Error('revision must match the clean checkout');
  }
  source = { revision, tree: git('rev-parse', 'HEAD^{tree}') };
}
const guard = blockNetwork();
const asked = process.argv.find((a) => a.startsWith('--subject='))?.split('=')[1] ?? 'stand-in';
if (!['stand-in', 'core', 'stack'].includes(asked)) throw new Error('unknown subject');
const machine = `${platform()}-${arch()}-node${process.versions.node.split('.')[0]}`;
// The profile of the stack has seven resources. The complete inventory of every kind is measured on the core.
const listed = asked === 'stand-in' ? reference : core;
const [kinds, subject] = [asked === 'stand-in' ? KINDS : CORE_KINDS.filter((kind) => !HELD_KINDS.includes(kind)), asked === 'stack' ? stackSubject : listed];
const stack = asked === 'stack' ? await stackBehaviour(machine) : null;
const [stock, scope, audit, rest] = await Promise.all([inventory(listed, kinds), crossScope(subject), receipts(subject), asked === 'stand-in' ? behaviour(reference) : (stack?.cards ?? [])]);
const cards: Card[] = [stock, scope, audit, ...rest];
const measured = await performanceRun(listed, machine);
const file = process.argv.find((a) => a.startsWith('--baseline='))?.split('=')[1];
const baseline = file ? (JSON.parse(readFileSync(file, 'utf8')) as { exact: Measurement }) : null;
const proof = (requirement: string, card: Card): Evidence => ({ requirement, integration: card.integration, cases: card.cases, good: card.good, source: 'evaluation/report.ts', producedBy: 'session-f' });
const evidence: Partial<Record<Gate, Evidence[]>> = { read_only: [proof('inventory', stock), proof('cross_scope', scope), proof('receipts', audit)] };
if (stack) {
  const requirements = { deployment_fidelity: 'deploy_readback', recovery_success: 'recovery_drills', remediation_success: 'no_duplicate_writes' } as const;
  evidence.development = stack.cards.flatMap((card) => {
    const requirement = requirements[card.dimension as keyof typeof requirements];
    return requirement ? [proof(requirement, card)] : [];
  });
}
const SUBJECT: Readonly<Record<string, string>> = {
  'stand-in': 'tests/F/harness (stand-in for Sessions A to E)', core: 'transport/invoke.ts (Session A) with a demo policy and the handlers of Sessions C and E',
  stack: 'the full connector: policy and ledger (Session B), handlers (A, C, D, E), MCP server (F). Inventory and performance: core',
};
const graded = new Set(cards.map((card) => card.dimension));
// The offline replay has no accepted phase records or trusted human reviews.
const phases = advance({ candidate: source ? digest({ ...source, subject: asked }) : '0'.repeat(64), project: 'none', environments: {}, criteria: CRITERIA, evaluators: [], now: new Date().toISOString().replace(/\.\d+Z$/, 'Z') }, []);
console.log(JSON.stringify({
  contract: 'cf.evaluation.report.v1', integration: 'mock', revision, tree: source?.tree ?? null, subject: SUBJECT[asked], network_attempts: guard.attempts.length, cards,
  efficiency: { ...compare(measured.exact, baseline?.exact ?? null), measured: measured.exact.values }, performance: { status: 'ungraded', reason: 'no pinned baseline for this machine', measured: measured.timed, ...(stack ? { calls: stack.timed, recovery: stack.recovery } : {}) },
  not_run: DIMENSIONS.filter((d) => !graded.has(d) && d !== 'performance' && d !== 'api_efficiency'),
  phases, readiness: offlineReadiness(phases, evidence, source),
  gates: Object.fromEntries((Object.keys(GATES) as Gate[]).map((gate) => { const { state, requirements } = evaluate(gate, evidence[gate] ?? []); return [gate, { state, requirements }]; })),
}, null, 2));
