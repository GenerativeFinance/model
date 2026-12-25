/**
 * Issue #48 through real code of every session that can take part: MCP server (F) -> `invoke` (A) -> policy, budget,
 * credentials, redaction and journal (B) -> handlers (A, C, E) -> adapters (A) -> simulated provider (F) and back.
 *
 * Session D does not implement the handler port yet, so its tools are not offered here. integration: mock
 */

import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { existsSync } from 'node:fs';
import { test, type TestContext } from 'node:test';
import type * as Core from '../../../index.ts';
import { peerHandlers } from '../../../mcp/handlers.ts';
import { McpServer, type JsonRecord } from '../../../mcp/server.ts';
import { SCENARIOS } from '../../../simulator/fixtures.ts';
import { SimulatedProvider, type Scenario } from '../../../simulator/provider.ts';
import { ACCOUNT, CANARY, EPOCH, fakeId, fakeUuid, ZONE } from '../../../simulator/world.ts';

const root = new URL('../../../', import.meta.url);
const missing = ['transport/invoke.ts', 'policy/connector.ts', 'metrics/connector.ts', 'inventory/handlers.ts'].filter((path) => !existsSync(new URL(path, root)));
const options = { skip: missing.length ? `not in this checkout: ${missing.join(', ')}` : false };
// Loaded by name, so that this file also type-checks where a session is absent.
const load = (path: string): Promise<any> => import(new URL(path, root).href);

interface More { readonly scenario?: Scenario; readonly handlers?: Core.ToolHandlers; readonly plans?: Core.PlanPort }
async function stack(t: TestContext, name = 'healthy', { scenario = SCENARIOS[name]!, handlers: extra = {}, plans }: More = {}) {
  const [core, mcp, transport, { ConnectorAuthority }, { Ledger }, { Keyring }, { References }, { Credentials }, { SyntheticVault }, { ceiling }, keys] = await Promise.all(
    ['index.ts', 'mcp/connector.ts', 'simulator/transport.ts', 'policy/connector.ts', 'policy/ledger.ts', 'policy/keyring.ts', 'identity/profile.ts',
      'identity/credentials.ts', 'identity/vault.ts', 'policy/operations.ts', 'tests/B/world.ts'].map(load));
  const provider = new SimulatedProvider(scenario);
  const clock: Core.Clock = transport.sessionClock();
  const seconds = (): number => Math.floor(clock.now() / 1000);
  const ledger = new Ledger(':memory:', new Keyring(keys.KEYS), seconds);
  t.after(() => { try { ledger.close(); } catch { /* A test closed it. */ } });
  ledger.releaseHalt(keys.sign('operator', { contract: 'gefi.cloudflare.halt-release.v1', halt_seq: ledger.status().halt_seq }));
  const vault = new SyntheticVault();
  const profiles = (['a', 'b'] as const).map((side) => keys.profileOf(side === 'a' ? 'demo-gefi' : 'demo-two', 'dev', (p: any) => {
    p.account.id = ACCOUNT[side];
    p.zones[0].id = ZONE[side];
    const resource = (alias: string, kind: string, id: string, zoned = false) => ({ alias, label: alias, kind, id, zone: zoned ? 'zone-a' : null, access: 'modify' });
    p.resources = [resource('worker-a', 'worker', 'worker-a'), resource('queue-a', 'queue', fakeId(`${side}:queue`)), resource('d1-a', 'd1', fakeUuid(`${side}:db`)), resource('dns-a', 'dns_record', fakeId(`${side}:dns-www`), true)];
  }));
  const tokens: string[] = [];
  for (const p of profiles) {
    ledger.activateProfile(keys.sign('issuer', p));
    for (const { role, handle } of p.vault) {
      const permissions = [...ceiling(role, 'dev')] as string[];
      const known = new Set(vault.canaries());
      vault.put({ handle, type: 'account_token', project: p.project, environment: 'dev', role, account: p.account.id, zones: [p.zones[0].id], permissions, not_before: seconds() - 60, expires_at: seconds() + 86_400 });
      const raw = vault.canaries().find((value: string) => !known.has(value));
      tokens.push(raw);
      provider.world.tokens.set(raw, { permissions: new Set(permissions), accounts: new Set([p.account.id]), zones: new Set([p.zones[0].id]), expiresAt: null, kind: 'account', status: 'active' });
    }
  }
  const references = new References(randomBytes(32));
  const credentials = new Credentials(vault, { verify: async () => ({ status: 'active', expires_at: null }) }, { lowestUsable: (h: string) => ledger.lowestUsable(h) }, seconds);
  const authority = new ConnectorAuthority({ ledger, references, credentials, clock: seconds, operations: core.OPERATIONS, approvalSubjectDigest: core.approvalSubjectDigest });
  const handlers = await peerHandlers({ project: 'demo-gefi', profile: 'demo-gefi', env: 'dev', side: 'a' }, scenario);
  const ports: Core.Ports = { ...authority.ports, transport: new transport.SimulatedTransport(provider), handlers: { ...handlers, ...extra }, ...(plans ? { plans } : {}) };
  const connector: { readonly invoke: Core.Invoke } = core.createConnector({ clock, enabledOperations: ['queues.edit'] });
  const refs = (index: number): Record<string, string> => Object.fromEntries(references.all(profiles[index]).map((r: any) => [r.type === 'scope' ? r.alias : r.resource.alias, r.ref]));

  const context: Core.HostContext = core.createHostContext(authority.contextFor({ kind: 'agent', id: 'demo-gefi-agent' }, 'task-one', 'session-one', 'demo-gefi', 'dev'));
  const sent: any[] = [];
  const server = new McpServer(mcp.connectorCatalogue(), new mcp.ConnectorHost({ invoke: connector.invoke, context: () => context, ports, clock }), (m) => sent.push(m), mcp.CONNECTOR_LIMITS);
  let id = 0;
  const ask = async (method: string, params: JsonRecord): Promise<any> => {
    const own = (id += 1);
    await server.receive({ jsonrpc: '2.0', id: own, method, params });
    return sent.find((m) => m.id === own).result;
  };
  await ask('initialize', { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'test', version: '0' } });
  await server.receive({ jsonrpc: '2.0', method: 'notifications/initialized' });
  let n = 0;
  const call = async (name: string, input: JsonRecord): Promise<any> => (await ask('tools/call', {
    name, arguments: { requestId: `00000000-0000-4000-8000-${String((n += 1)).padStart(12, '0')}`, profile: 'demo-gefi', env: 'dev', version: 1, deadlineMs: 5000, ...input },
  })).structuredContent;
  return { ask, call, core, keys, references, seconds, ledger, vault, provider, sent, tokens, refs, profiles, events: () => ledger.journal.events('demo-gefi') as any[] };
}
const codeOf = (r: any): string => (r.status === 'error' ? `${r.error.code}/${r.error.reason}` : r.status);
const window = { start: new Date(EPOCH - 3 * 3_600_000).toISOString().replace('.000Z', 'Z'), end: new Date(EPOCH).toISOString().replace('.000Z', 'Z') };

test('a read goes through every session and leaves one closed attempt in the ledger', options, async (t) => {
  const s = await stack(t);
  const listed = await s.call('cf_list', { kind: 'worker', page: { limit: 10 } });
  assert.equal(listed.status, 'ok', JSON.stringify(listed));
  assert.equal(listed.integration, 'mock');
  assert.deepEqual(listed.data.resources.map((r: any) => r.label), ['worker-a']);
  const inspected = await s.call('cf_inspect', { ref: listed.data.resources[0].ref, view: 'bindings' });
  // The profile holds the queue and the database. The store and the bucket belong to nobody here, and the answer says so.
  assert.deepEqual([inspected.status, inspected.coverage.gaps], ['partial', ['binding_target_not_assigned']], JSON.stringify(inspected));
  assert.ok(inspected.data.items.length > 0);
  assert.deepEqual(s.ledger.attempts().map((a: any) => a.state), ['succeeded', 'succeeded']);
  const outcomes = s.events().filter((e) => e.event === 'connector_outcome');
  assert.deepEqual(outcomes.map((e) => `audit-${e.record_digest.slice(0, 40)}`), [listed.auditId, inspected.auditId]);
  s.ledger.journal.verify('demo-gefi');
  const all = JSON.stringify([s.sent, s.events()]);
  for (const secret of [CANARY, ...s.tokens, ACCOUNT.a, ACCOUNT.b]) assert.ok(!all.includes(secret), 'nothing private leaves');
  assert.ok(s.provider.calls.length >= 2);
  assert.equal(s.provider.effects.length, 0);
});

test("Session C's search shows a project only its own handles, and spends no provider call", options, async (t) => {
  const s = await stack(t);
  const mine = s.refs(0);
  const search = (prefix: string): Promise<any> => s.call('cf_search', { kinds: ['worker', 'queue', 'd1_database'], prefix, page: { limit: 100 } });
  for (const [prefix, alias] of [['work', 'worker-a'], ['QUEUE', 'queue-a'], ['d1', 'd1-a']] as const) {
    const found = await search(prefix);
    assert.notEqual(found.status, 'error', JSON.stringify(found));
    assert.deepEqual(found.data.matches.map((m: any) => m.ref), [mine[alias]]);
  }
  // The world holds a second Worker. Nobody assigned it, so it is not mentioned.
  assert.deepEqual((await search('worker-b')).data.matches, []);
  assert.equal(s.provider.calls.length, 0);
  // No request, so no attempt to close. Each answer still has its record.
  assert.equal(s.ledger.attempts().length, 0);
  assert.equal(s.events().filter((e) => e.event === 'connector_outcome').length, 4);
});

test('foreign handles, unknown tools and changes are refused before the provider', options, async (t) => {
  const s = await stack(t);
  const theirs = s.refs(1)['worker-a']!;
  assert.match(codeOf(await s.call('cf_inspect', { ref: theirs, view: 'summary' })), /denied/);
  assert.match(codeOf(await s.call('cf_inspect', { ref: 'ref-invented', view: 'summary' })), /denied/);
  assert.match(codeOf(await s.call('cf_list', { kind: 'worker', page: { limit: 10 }, profile: 'demo-two' })), /denied/);
  const change = { planDigest: 'd'.repeat(64), approvalRef: 'approval-1', idempotencyKey: 'demo-key-00000001' };
  for (const tool of ['cf_apply', 'cf_rollback', 'cf_deploy']) assert.equal((await s.call(tool, change)).status, 'error', tool);
  assert.equal(s.provider.calls.length, 0);
});

test('withdrawal and halt end the session for the next call', options, async (t) => {
  for (const stop of ['withdraw', 'halt'] as const) {
    const s = await stack(t);
    const read = { kind: 'worker', page: { limit: 10 } };
    assert.equal((await s.call('cf_list', read)).status, 'ok');
    const before = s.provider.calls.length;
    if (stop === 'halt') s.ledger.engageHalt();
    else s.ledger.withdraw((await load('tests/B/world.ts')).sign('operator', { contract: 'gefi.cloudflare.withdrawal.v1', node: 'principal', identity: 'demo-gefi-agent' }));
    assert.match(codeOf(await s.call('cf_list', read)), /scope_revoked/, stop);
    assert.equal(s.provider.calls.length, before, stop);
  }
});

test('provider faults reach the client as faults and close the attempt', options, async (t) => {
  for (const [scenario, wanted] of [['throttling_storm', /rate_limited/], ['wrong_type', /provider_schema_changed/], ['missing_result', /provider_schema_changed/]] as const) {
    const s = await stack(t, scenario);
    assert.match(codeOf(await s.call('cf_list', { kind: 'worker', page: { limit: 10 } })), wanted, scenario);
    assert.deepEqual(s.ledger.attempts().map((a: any) => a.state), ['failed'], scenario);
  }
});

/**
 * One approved change. The handler is a stand-in for Session D's: it reads the queue, then sends what the plan says.
 * Policy, approval, ledger and credentials are Session B's, and nothing in the path is told that it is a test.
 */
async function changing(t: TestContext, faults: Scenario['faults'] = [], between: (s: any) => void = () => {}) {
  const plans = new Map<string, any>();
  let s: any;
  const cf_apply = async (_: unknown, scope: Core.HandlerScope): Promise<any> => {
    const target = scope.context.resources.find((r) => r.ref === (scope.plan as any).ref)!;
    const { value } = await scope.gateway.read('queues.get', { target });
    between(s);
    await scope.gateway.mutate('queues.edit', { target, observedDigest: s.core.digest(value), body: { settings: { delivery_delay: 5 } } });
    return { data: { jobRef: 'job-1', state: 'succeeded', beforeDigest: s.core.digest(value) } };
  };
  s = await stack(t, 'healthy', { scenario: { name: 'change', seed: 1, faults }, handlers: { cf_apply } as Core.ToolHandlers, plans: { get: async (_, digest) => plans.get(digest) ?? null } });
  const [{ digest }, { resourceKey }, { stamp }] = await Promise.all(['policy/canonical.ts', 'identity/profile.ts', 'policy/shape.ts'].map(load));
  const [profile] = s.profiles;
  const queue = profile.resources.find((r: any) => r.alias === 'queue-a');
  // The state that the reviewer saw, read by somebody else before the change.
  const other = new SimulatedProvider(SCENARIOS['healthy']!);
  const token = other.issueToken('reviewer', { permissions: ['Queues Metadata Read'], accounts: [ACCOUNT.a], zones: [] });
  const seen = JSON.parse(Buffer.from((await other.send({ method: 'GET', url: `https://api.cloudflare.com/client/v4/accounts/${ACCOUNT.a}/queues/${queue.id}`, token })).body).toString('utf8')).result;
  assert.equal(seen.queue_id, queue.id);
  const now = s.seconds();
  const plan = {
    contract: 'gefi.cloudflare.plan.v1', project: 'demo-gefi', environment: 'dev', profile_digest: digest(profile), operation: 'update', kind: 'queue', ref: s.refs(0)['queue-a'],
    resource_key: resourceKey(profile, queue), base_state_digest: digest(seen), desired_state_digest: digest('wanted'), artifact_digest: null, max_cost_microusd: 1000,
    created_at: stamp(now), expires_at: stamp(now + 3600),
  };
  plans.set(digest(plan), plan);
  const approval = {
    contract: 'gefi.cloudflare.approval.v1', approval_id: 'approval-1', nonce: 'a'.repeat(32), principal: { kind: 'agent', id: 'demo-gefi-agent' }, task: 'task-one', project: 'demo-gefi', environment: 'dev',
    profile_digest: plan.profile_digest, operation: 'update', resource_key: plan.resource_key, expected_state_digest: plan.base_state_digest, plan_digest: digest(plan), artifact_digest: null,
    max_cost_microusd: 1000, policy_epoch: s.ledger.status().epoch, issued_at: stamp(now), expires_at: stamp(now + 900),
  };
  const input = { planDigest: digest(plan), approvalRef: 'approval-1', idempotencyKey: 'demo-key-00000001' };
  return { ...s, apply: (more: object = {}) => s.call('cf_apply', { ...input, ...more }), approve: () => s.ledger.recordApproval(s.keys.sign('reviewer', approval)), edits: () => s.provider.calls.filter((c: any) => c.operation === 'storage_change.patch.queues').length };
}

test('a change runs once after a person approved it, and never before', options, async (t) => {
  const s = await changing(t);
  assert.match(codeOf(await s.apply()), /denied\/approval_/);
  assert.equal(s.provider.calls.length, 0, 'no approval, no request');
  s.approve();
  const done = await s.apply({ idempotencyKey: 'demo-key-00000002' });
  assert.equal(done.status, 'ok', JSON.stringify(done));
  assert.deepEqual(s.provider.effects.map((e: any) => [e.operation, e.complete]), [['storage_change.patch.queues', true]]);
  // The same call again tells the recorded result. Another call cannot use the approval again.
  assert.deepEqual((await s.apply({ idempotencyKey: 'demo-key-00000002' })).data, done.data);
  assert.equal((await s.apply({ idempotencyKey: 'demo-key-00000003' })).status, 'error');
  assert.equal(s.edits(), 1);
  assert.deepEqual(s.ledger.attempts().map((a: any) => a.state).filter((x: string) => x === 'succeeded'), ['succeeded']);
  assert.ok(s.events().some((e: any) => e.event === 'connector_change' && e.approval_id === 'approval-1'));
  s.ledger.journal.verify('demo-gefi');
  for (const secret of s.tokens) assert.ok(!JSON.stringify([s.sent, s.events()]).includes(secret));
});

test('a change stops when the state moved or when somebody halts between reading and sending', options, async (t) => {
  await t.test('halt', async (u) => {
    const s = await changing(u, [], (stack) => stack.ledger.engageHalt());
    s.approve();
    assert.equal((await s.apply()).status, 'error');
    assert.equal(s.edits(), 0);
  });
  await t.test('another state', async (u) => {
    const s = await changing(u);
    s.approve();
    const queue = s.provider.world.collections.get('queues').find((r: any) => r.account === ACCOUNT.a);
    queue.body.settings = { ...queue.body.settings, delivery_delay: 60 };
    assert.match(codeOf(await s.apply()), /source_changed/);
    assert.equal(s.edits(), 0);
    assert.equal(s.provider.effects.length, 0);
  });
});

test('a lost answer is unknown, and the change is not sent again', options, async (t) => {
  const s = await changing(t, [{ kind: 'lost_acknowledgement', operation: 'storage_change.patch.queues' }]);
  s.approve();
  const lost = await s.apply();
  assert.deepEqual([lost.error.code, lost.error.retryable], ['unknown_effect', false]);
  assert.equal((await s.apply()).status, 'error');
  assert.equal(s.edits(), 1);
  assert.ok(s.ledger.attempts().some((a: any) => a.state === 'unknown'));
});

// The rest of issue #48 for metrics and events: Session B's port knows five of the eighteen tools.
test('monitoring tools of Session E are offered, and Session B refuses them until its port knows them', options, async (t) => {
  const s = await stack(t);
  const { tools } = await s.ask('tools/list', {});
  t.diagnostic(`offered: ${tools.map((x: any) => x.name).join(', ')}`);
  assert.ok(tools.some((x: any) => x.name === 'cf_metrics'));
  const ref = s.refs(0)['worker-a']!;
  const refused = await s.call('cf_metrics', { refs: [ref], metric: 'requests', window, bucketSeconds: 3600, page: { limit: 10 } });
  assert.match(codeOf(refused), /policy_denied/, JSON.stringify(refused));
  assert.equal(s.provider.calls.length, 0);
});
