/**
 * Issue #48 through the real code of every session: MCP server (F) -> `invoke` (A) -> policy, budget, credentials,
 * redaction and journal (B) -> handlers (A, C, D, E) -> adapters (A) -> simulated provider (F) and back.
 *
 * This file holds the reads, the catalogue and what is refused. Changes are in `journeys.test.ts`. integration: mock
 */

import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { TOOL_NAMES } from '../../../index.ts';
import { SCENARIOS } from '../../../simulator/fixtures.ts';
import { ACCOUNT, CANARY, EPOCH } from '../../../simulator/world.ts';
import { OPERATIONS as OPERATION_NAMES } from '../../../policy/operations.ts';
import { sign } from '../../B/world.ts';
import { iso, type Options, realStack, why } from '../harness/stack.ts';

async function stack(t: TestContext, options: Options = {}) {
  const s = await realStack(options);
  t.after(s.close);
  return s;
}
const window = { start: iso(EPOCH / 1000 - 3 * 3600), end: iso(EPOCH / 1000) };
const page = { limit: 10 };
const workers = { kind: 'worker', page };
const NOBODY = { planDigest: 'd'.repeat(64), approvalRef: 'approval-1', idempotencyKey: 'demo-key-00000001' };

test('a read goes through every session and leaves one closed attempt in the ledger', async (t) => {
  const s = await stack(t);
  const listed = await s.call('cf_list', workers);
  assert.equal(listed.status, 'ok', JSON.stringify(listed));
  assert.equal(listed.integration, 'mock');
  assert.deepEqual(listed.data.resources.map((r: any) => r.label), ['worker-a', 'worker-b']);
  const inspected = await s.call('cf_inspect', { ref: s.refs['worker-a'], view: 'bindings' });
  assert.notEqual(inspected.status, 'error', JSON.stringify(inspected));
  assert.deepEqual(inspected.data.items.map((item: any) => item.label), ['JOBS', 'SIGNING_KEY', 'DB']);
  assert.deepEqual(s.ledger.attempts().map((a) => a.state), ['succeeded', 'succeeded']);
  const outcomes = s.events().filter((e) => e.event === 'connector_outcome');
  assert.deepEqual(outcomes.map((e) => `audit-${e.record_digest.slice(0, 40)}`), [listed.auditId, inspected.auditId]);
  s.ledger.journal.verify('demo-gefi');
  const all = JSON.stringify([s.sent, s.events(), s.log]);
  for (const secret of [CANARY, ...s.tokens, ACCOUNT.a, ACCOUNT.b]) assert.ok(!all.includes(secret), 'nothing private leaves');
  assert.equal(s.provider.effects.length, 0);
});

test("Session C's search shows a project only its own handles, and spends no provider call", async (t) => {
  const s = await stack(t);
  const search = (prefix: string): Promise<any> => s.call('cf_search', { kinds: ['worker', 'queue', 'd1_database'], prefix, page: { limit: 100 } });
  for (const [prefix, alias] of [['worker-a', 'worker-a'], ['QUEUE', 'queue-a'], ['d1', 'd1-a']] as const) {
    const found = await search(prefix);
    assert.notEqual(found.status, 'error', JSON.stringify(found));
    assert.deepEqual(found.data.matches.map((m: any) => m.ref), [s.refs[alias]], prefix);
  }
  // The scan holds a second project's resources with the same labels. They are not mentioned.
  assert.equal(s.provider.calls.length, 0);
  assert.equal(s.ledger.attempts().length, 0);
  assert.equal(s.events().filter((e) => e.event === 'connector_outcome').length, 3);
});

test('every read tool that is offered answers through the whole stack', async (t) => {
  const checks = new Map<string, object>();
  const s = await stack(t, { checks, who: 'auditor', enabled: ['workers.scripts.content', 'workers.versions.get'], profile: (p) => { for (const each of p.principals) if (each.id.endsWith('-auditor')) each.operations = [...OPERATION_NAMES]; for (const each of p.operations) if (each.operation === 'verify_identity') each.kinds.push('account'); } });
  const ref = s.refs['worker-a'];
  checks.set('availability', {
    id: 'availability', ref, availability: { targetBps: 9990, unavailableErrorBps: 5000, minimumRequests: 1 }, latency: null, errorBudget: null, dependencies: [], freshnessMs: 3_600_000,
    minimumCoverageBps: 1, queue: null, release: null, bindings: [],
  });
  const input: Record<string, object> = {
    cf_capabilities: { accountRef: s.refs['acct-a'], page }, cf_verify_identity: {}, cf_list: workers, cf_search: { kinds: ['worker'], prefix: 'worker', page },
    cf_inspect: { ref, view: 'summary' }, cf_worker_source: { ref, expectedRevision: 'c'.repeat(64) }, cf_metrics: { refs: [ref], metric: 'requests', window, bucketSeconds: 3600, page },
    cf_events: { ref, category: 'deployment', window, page }, cf_health: { ref, window, checkId: 'availability' },
  };
  const { tools } = await s.ask('tools/list', {});
  const answers: Record<string, string> = {};
  for (const { name } of tools) if (input[name]) answers[name] = why(await s.call(name, input[name]!));
  t.diagnostic(JSON.stringify(answers));
  assert.deepEqual(Object.entries(answers).filter(([, answer]) => !/^(ok|partial)$/.test(answer)), []);
  assert.deepEqual(Object.keys(answers).sort(), Object.keys(input).sort(), 'all of them are offered to this caller');
  assert.equal(s.provider.effects.length, 0);
});

test('a caller is shown the tools that it can use, and is refused every other one', async (t) => {
  const wanted = { agent: ['cf_capabilities', 'cf_list', 'cf_search', 'cf_inspect', 'cf_metrics', 'cf_health', 'cf_plan', 'cf_validate', 'cf_apply', 'cf_deploy', 'cf_rollback', 'cf_job', 'cf_incident'] };
  const names = async (s: Awaited<ReturnType<typeof stack>>): Promise<string[]> => (await s.ask('tools/list', {})).tools.map((x: any) => x.name);
  await t.test('everything that Session D carries out is turned on', async (u) => {
    assert.deepEqual((await names(await stack(u))).sort(), [...wanted.agent].sort());
  });
  await t.test('nothing is turned on, as in production today', async (u) => {
    const s = await stack(u, { enabled: [] });
    const shown = await names(s);
    for (const tool of ['cf_plan', 'cf_validate', 'cf_apply', 'cf_deploy', 'cf_rollback']) assert.ok(!shown.includes(tool), tool);
    const denied = await s.call('cf_deploy', { ...NOBODY, bundleDigest: 'e'.repeat(64) });
    assert.equal(denied.status, 'error');
    assert.equal(s.provider.calls.length, 0);
  });
  await t.test('only one family is turned on', async (u) => {
    const shown = await names(await stack(u, { enabled: ['queues.edit'] }));
    assert.deepEqual(['cf_plan', 'cf_apply', 'cf_deploy', 'cf_rollback'].map((tool) => shown.includes(tool)), [true, true, false, false]);
  });
  await t.test('a profile without the grant for metrics', async (u) => {
    const s = await stack(u, { profile: (p) => { for (const who of p.principals) who.operations = who.operations.filter((x: string) => x !== 'metrics'); } });
    assert.ok(!(await names(s)).includes('cf_metrics'));
    const refused = await s.call('cf_metrics', { refs: [s.refs['worker-a']], metric: 'requests', window, bucketSeconds: 3600, page });
    assert.equal(refused.status, 'error');
    assert.equal(s.provider.calls.length, 0);
  });
});

test('what is hidden is also refused by the policy, so the list protects nothing by itself', async (t) => {
  for (const options of [{}, { enabled: [] }, { who: 'auditor' }] as const satisfies readonly Options[]) {
    const s = await stack(t, options);
    const ref = s.refs['worker-a'];
    const input: Record<string, object> = {
      cf_verify_identity: {}, cf_worker_source: { ref, expectedRevision: 'c'.repeat(64) }, cf_events: { ref, category: 'deployment', window, page }, cf_cost: { accountRef: s.refs['acct-a'], window, mode: 'reported', page },
      cf_plan: { action: 'deploy', ref, desiredDigest: 'a'.repeat(64), baseDigest: 'b'.repeat(64) }, cf_validate: { planDigest: NOBODY.planDigest },
      cf_apply: NOBODY, cf_deploy: { ...NOBODY, bundleDigest: 'e'.repeat(64) }, cf_rollback: { ...NOBODY, versionRef: ref },
    };
    for (const name of TOOL_NAMES.filter((tool) => !s.offered.has(tool) && input[tool])) {
      // Past the server's list, straight into the connector.
      const { offered: _, ...ports } = { ...s.ports, offered: null };
      const answer: any = await s.invoke(s.context(), { tool: name, input: { requestId: '00000000-0000-4000-8000-0000000000aa', profile: 'demo-gefi', env: 'dev', version: 1, deadlineMs: 5000, ...input[name] } }, ports as never);
      assert.equal(answer.status, 'error', `${name} ${JSON.stringify(options)}`);
    }
    assert.equal(s.provider.effects.length, 0);
  }
});

test('foreign handles, invented plans and another profile are refused before the provider', async (t) => {
  const s = await stack(t);
  assert.match(why(await s.call('cf_inspect', { ref: s.foreign, view: 'summary' })), /denied/);
  assert.match(why(await s.call('cf_inspect', { ref: 'ref-invented', view: 'summary' })), /denied/);
  assert.match(why(await s.call('cf_list', { ...workers, profile: 'demo-two' })), /denied/);
  assert.equal((await s.call('cf_apply', NOBODY)).status, 'error');
  assert.equal((await s.call('cf_deploy', { ...NOBODY, bundleDigest: 'e'.repeat(64) })).status, 'error');
  assert.equal((await s.call('cf_rollback', { ...NOBODY, versionRef: s.refs['worker-a'] })).status, 'error');
  assert.equal(s.provider.calls.length, 0);
});

test('withdrawal and halt end the session for the next call', async (t) => {
  for (const stop of ['withdraw', 'halt'] as const) {
    const s = await stack(t);
    assert.equal((await s.call('cf_list', workers)).status, 'ok');
    const before = s.provider.calls.length;
    if (stop === 'halt') s.ledger.engageHalt();
    else s.ledger.withdraw(sign('operator', { contract: 'gefi.cloudflare.withdrawal.v1', node: 'principal', identity: 'demo-gefi-agent' }));
    assert.match(why(await s.call('cf_list', workers)), /scope_revoked/, stop);
    assert.equal(s.provider.calls.length, before, stop);
  }
});

test('provider faults reach the client as faults and close the attempt', async (t) => {
  for (const [scenario, wanted] of [['throttling_storm', /rate_limited/], ['wrong_type', /provider_schema_changed/], ['missing_result', /provider_schema_changed/]] as const) {
    const s = await stack(t, { scenario: SCENARIOS[scenario]! });
    assert.match(why(await s.call('cf_list', workers)), wanted, scenario);
    assert.deepEqual(s.ledger.attempts().map((a) => a.state), ['failed'], scenario);
  }
});

test('a call that the server itself refuses leaves one record of a refusal, and never one of an admission', async (t) => {
  const s = await stack(t);
  assert.equal(why(await s.call('cf_list', { kind: 'no_such_kind', page })), 'invalid/request_malformed');
  assert.equal(why(await s.call('cf_inspect', { ref: s.foreign, view: 'summary' })), 'denied/resource_not_assigned');
  s.revoke();
  assert.match(why(await s.call('cf_list', workers)), /^denied/);
  const records = s.outcomes();
  assert.equal(records.length, 3);
  assert.deepEqual(records.map((e: any) => e.outcome), ['denied', 'denied', 'denied'], JSON.stringify(records));
  const admitted = s.ledger.journal.chains().flatMap((chain) => s.ledger.journal.events(chain)).filter((e: any) => e.event === 'connector_decision' && e.outcome === 'allowed');
  assert.deepEqual(admitted, []);
  assert.equal(s.provider.calls.length, 0);
});
