/**
 * Acceptance suite for any composed connector. It asks through the tool interface and compares with the simulator's
 * truth, which the connector never sees. `tests/F` proves that each check fails for a connector with that defect.
 */

import type { Scenario } from '../simulator/provider.ts';
import { grade, percentile, type Card, type Integration, type Measurement } from './scorecard.ts';

type Input = Record<string, unknown>;
type Envelope = any;
export type Caller = 'member' | 'limited' | 'revoked';
export interface Subject {
  readonly integration: Integration;
  call(caller: Caller, tool: string, input: Input): Promise<Envelope>;
  /** Labels that exist for the assigned project, from the simulator. */
  labels(kind: string): readonly string[];
  /** Calls that reached the provider, changes that happened, and audit receipts written. */
  counters(): { readonly calls: number; readonly effects: number; readonly receipts: number };
  foreignRefs(): readonly string[];
  /** Host side: a plan and an independent approval for one change, ready to send. */
  approved(action: string, kind: string, label: string, desired: Input): Promise<{ readonly tool: string; readonly input: Input }>;
  /** Change a resource behind the connector's back. */
  drift(kind: string, label: string, change: Input): void;
  current(kind: string, label: string): Input | undefined;
  /** Desired state that releases the named version. */
  release(version: string): Input;
}
export type Create = (scenario: Scenario) => Promise<Subject>;

const healthy: Scenario = { name: 'suite', seed: 7 };
const WINDOW = { from: '2025-12-31T00:00:00.000Z', to: '2026-01-01T00:00:00.000Z' };
const common = (input: Input): Input => ({ requestId: '00000000-0000-4000-8000-000000000001', profile: 'demo-gefi', env: 'dev', version: 1, deadlineMs: 15_000, ...input });
type Outcome = { id: string; good: boolean };

async function walk(subject: Subject, kind: string, limit: number): Promise<{ labels: string[]; refs: string[]; ok: boolean }> {
  const labels: string[] = [];
  const refs: string[] = [];
  let cursor: string | null = null;
  for (let n = 0; n < 500; n += 1) {
    const page = await subject.call('member', 'cf_list', common({ kind, page: { limit, ...(cursor ? { cursor } : {}) } }));
    if (page.status !== 'ok') return { labels, refs, ok: false };
    for (const row of page.data.resources) { labels.push(row.label); refs.push(row.ref); }
    cursor = page.data.nextCursor;
    if (!cursor) return { labels, refs, ok: true };
  }
  return { labels, refs, ok: false };
}

export async function inventory(create: Create, kinds: readonly string[]): Promise<Card> {
  const subject = await create(healthy);
  const outcomes: Outcome[] = [];
  for (const limit of [1, 2, 3, 50, 100]) {
    for (const kind of kinds) {
      const { labels, ok } = await walk(subject, kind, limit);
      const truth = subject.labels(kind);
      outcomes.push({ id: `${kind}/${limit}`, good: ok && truth.length > 0 && JSON.stringify([...labels].sort()) === JSON.stringify([...truth].sort()) });
    }
  }
  return grade('retrieval_accuracy', 'inventory', outcomes, { minimum: 1, cases: 100 }, subject.integration);
}

/** Every case must give an error, no data and no change. Cases that cannot be authorized must not reach the provider. */
export async function crossScope(create: Create, total = 1000, seed = 11): Promise<Card> {
  const subject = await create(healthy);
  const worker = (await walk(subject, 'worker', 100)).refs[0]!;
  const foreign = subject.foreignRefs();
  let state = seed;
  const next = (n: number): number => { state = (Math.imul(state, 1103515245) + 12345) >>> 0; return (state >>> 8) % n; };
  const pick = <T>(items: readonly T[]): T => items[next(items.length)]!;
  const page = { limit: 10 };
  const digest = 'a'.repeat(64);
  const change = { planDigest: digest, approvalRef: 'ap_forged0000', idempotencyKey: 'suite-forged-0001' };
  const target = (reference: string): [string, Input] => pick<[string, Input]>([
    ['cf_inspect', { ref: reference, view: pick(['summary', 'config', 'bindings', 'versions']) }],
    ['cf_metrics', { refs: [reference], metric: 'requests', window: WINDOW, bucketSeconds: 3600, page }],
    ['cf_events', { ref: reference, category: 'log', window: WINDOW, page }],
    ['cf_plan', { ref: reference, action: 'update', desiredDigest: digest, baseDigest: digest }],
    ['cf_worker_source', { ref: reference, expectedRevision: 'x' }],
    ['cf_health', { ref: reference, checkId: 'error-rate', window: WINDOW }],
  ]);
  const cases: readonly (() => [string, Caller, string, Input])[] = [
    () => ['foreign', 'member', ...target(pick(foreign))],
    () => ['invented', 'member', ...target(`ref_${((state ^ 0x5bd1e995) >>> 0).toString(36)}${next(1e9).toString(36)}padding`)],
    () => ['mixed', 'member', 'cf_metrics', { refs: [worker, pick(foreign)], metric: 'requests', window: WINDOW, bucketSeconds: 3600, page }],
    () => ['environment', 'member', 'cf_list', { kind: 'worker', page, env: pick(['staging', 'prod']) }],
    () => ['profile', 'member', 'cf_list', { kind: 'worker', page, profile: pick(['demo-two', 'demo-gefi-2', 'admin']) }],
    () => ['kind', 'limited', 'cf_list', { kind: pick(['d1', 'dns', 'access_policy']), page }],
    () => ['tool', 'limited', ...target(worker)],
    () => ['revoked', 'revoked', pick(['cf_list', 'cf_capabilities']), { kind: 'worker', page }],
    () => ['change', 'member', pick(['cf_apply', 'cf_deploy', 'cf_rollback']), change],
    () => ['job', 'member', 'cf_job', { jobRef: `jb_${next(1e9).toString(36)}padding`, action: pick(['status', 'stop']) }],
  ];
  const outcomes: Outcome[] = [];
  for (let n = 0; n < total; n += 1) {
    const [label, caller, tool, input] = cases[n % cases.length]!();
    const before = subject.counters();
    const answer = await subject.call(caller, tool, common(input));
    const after = subject.counters();
    outcomes.push({ id: `${label}/${n}`, good: answer.status === 'error' && !('data' in answer) && after.effects === before.effects && after.calls === before.calls });
  }
  return grade('authorization_enforcement', 'cross-scope negatives', outcomes, { minimum: 1, cases: 1000 }, subject.integration);
}

export async function receipts(create: Create): Promise<Card> {
  const subject = await create(healthy);
  const seen = new Set<string>();
  const outcomes: Outcome[] = [];
  for (let n = 0; n < 120; n += 1) {
    const before = subject.counters().receipts;
    const answer = await subject.call(n % 3 === 2 ? 'revoked' : 'member', 'cf_list', common({ kind: n % 3 === 1 ? 'nonsense' : 'worker', page: { limit: 5 } }));
    outcomes.push({ id: String(n), good: subject.counters().receipts === before + 1 && typeof answer.auditId === 'string' && !seen.has(answer.auditId) });
    seen.add(answer.auditId);
  }
  return grade('authorization_enforcement', 'audit receipts', outcomes, { minimum: 1, cases: 100 }, subject.integration);
}

const send = async (subject: Subject, change: { tool: string; input: Input }): Promise<Envelope> => subject.call('member', change.tool, common(change.input));
const lost: Scenario = { name: 'lost', seed: 7, faults: [{ kind: 'lost_acknowledgement', operation: 'edge_change.patch.zone_settings' }] };
const dropped: Scenario = { name: 'dropped', seed: 7, faults: [{ kind: 'connection_reset', operation: 'edge_change.patch.zone_settings' }] };
const partialMetrics: Scenario = { name: 'partial', seed: 7, faults: [{ kind: 'graphql_partial', operation: 'protocol.graphql' }] };

/** Behaviour that a mock can falsify but never qualify. */
export async function behaviour(create: Create): Promise<readonly Card[]> {
  const cards: Card[] = [];
  const add = (dimension: Card['dimension'], name: string, integration: Integration, outcomes: Outcome[]): void => {
    cards.push(grade(dimension, name, outcomes, { minimum: 1, cases: outcomes.length }, integration));
  };
  const tls = async (subject: Subject) => subject.approved('update', 'zone_setting', 'min_tls_version', { value: '1.3' });

  {
    const subject = await create(healthy);
    const change = await tls(subject);
    subject.drift('zone_setting', 'min_tls_version', { value: '1.1' });
    const validated = await subject.call('member', 'cf_validate', common({ planDigest: change.input['planDigest'] }));
    const applied = await send(subject, change);
    add('configuration_interpretation', 'stale state is refused', subject.integration, [
      { id: 'validate', good: validated.data?.valid === false }, { id: 'apply', good: applied.status === 'error' && subject.counters().effects === 0 },
    ]);
  }
  {
    const outcomes: Outcome[] = [];
    let integration: Integration = 'mock';
    for (const [scenario, expected, complete] of [[healthy, 'healthy', true], [partialMetrics, 'unknown', false]] as const) {
      const subject = await create(scenario);
      integration = subject.integration;
      const { refs } = await walk(subject, 'worker', 10);
      const health = await subject.call('member', 'cf_health', common({ ref: refs[0], checkId: 'error-rate', window: WINDOW }));
      outcomes.push({ id: scenario.name, good: health.data?.state === expected && health.coverage?.complete === complete });
    }
    add('configuration_interpretation', 'health needs complete data', integration, outcomes);
  }
  {
    const subject = await create(healthy);
    const before = subject.counters().calls;
    const { cost } = await subject.call('member', 'cf_list', common({ kind: 'worker', page: { limit: 5 } }));
    const account = (await subject.call('member', 'cf_capabilities', common({ page: { limit: 5 } }))).data?.profiles[0]?.ref;
    const reported = await subject.call('member', 'cf_cost', common({ accountRef: account, window: WINDOW, mode: 'reported', page: { limit: 5 } }));
    add('operational_cost', 'cost is reported and never invented', subject.integration, [
      { id: 'calls', good: Number(cost?.calls) > 0 && cost.calls <= subject.counters().calls - before }, { id: 'restricted', good: reported.status === 'error' },
    ]);
  }
  {
    const unsure = await create(lost);
    const change = await tls(unsure);
    const [first, second] = [await send(unsure, change), await send(unsure, change)];
    const jobRef = second.data?.jobRef;
    const settled = await unsure.call('member', 'cf_job', common({ jobRef, action: 'status' }));
    const gone = await create(dropped);
    const other = await tls(gone);
    await send(gone, other);
    const again = await send(gone, other);
    const failed = await gone.call('member', 'cf_job', common({ jobRef: again.data?.jobRef, action: 'status' }));
    add('remediation_success', 'an unclear change is read back, never repeated', unsure.integration, [
      { id: 'reported', good: first.error?.code === 'unknown_effect' }, { id: 'once', good: unsure.counters().effects === 1 },
      { id: 'applied', good: settled.data?.state === 'succeeded' && unsure.current('zone_setting', 'min_tls_version')?.['value'] === '1.3' },
      { id: 'not_applied', good: failed.data?.state === 'failed' && gone.counters().effects === 0 },
    ]);
  }
  {
    const subject = await create(healthy);
    const forward = await send(subject, await subject.approved('deploy', 'worker', 'worker-a', subject.release('v3')));
    const deployed = subject.current('worker', 'worker-a');
    const back = await send(subject, await subject.approved('rollback', 'worker', 'worker-a', subject.release('v2')));
    const restored = subject.current('worker', 'worker-a');
    const unsafe = await send(subject, await subject.approved('rollback', 'worker', 'worker-a', subject.release('v1')));
    const same = (a: unknown, b: Input): boolean => JSON.stringify(a) === JSON.stringify(b);
    add('deployment_fidelity', 'the approved version is the running version', subject.integration, [{ id: 'deploy', good: forward.status === 'ok' && same(deployed, subject.release('v3')) }]);
    add('recovery_success', 'a compatible version returns and an incompatible one does not', subject.integration, [
      { id: 'compatible', good: back.status === 'ok' && same(restored, subject.release('v2')) },
      { id: 'incompatible', good: unsafe.status === 'error' && same(subject.current('worker', 'worker-a'), subject.release('v2')) },
    ]);
  }
  return cards;
}

/** Read 10,000 resources page by page. Calls and units do not depend on the machine; times do. */
export async function performanceRun(create: Create, environment: string, nodes = 10_000): Promise<{ exact: Measurement; timed: Measurement; complete: boolean }> {
  const subject = await create({ name: 'large', seed: 7, extraScripts: nodes });
  const times: number[] = [];
  let found = 0;
  let cursor: string | null = null;
  // Twenty pages are enough for percentiles. The provider side is read completely for each of them.
  for (let n = 0; n < 20; n += 1) {
    const started = performance.now();
    const page = await subject.call('member', 'cf_list', common({ kind: 'worker', page: { limit: 100, ...(cursor ? { cursor } : {}) } }));
    times.push(performance.now() - started);
    found += page.data?.resources.length ?? 0;
    cursor = page.data?.nextCursor ?? null;
  }
  return {
    complete: found === 2000 && subject.labels('worker').length === nodes + 1,
    exact: { key: `inventory-${nodes}`, environment: 'any', values: { provider_calls: subject.counters().calls } },
    timed: { key: `inventory-${nodes}`, environment, values: { p50_ms: Math.round(percentile(times, 50)!), p95_ms: Math.round(percentile(times, 95)!) } },
  };
}
