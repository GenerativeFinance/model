/**
 * Session A's real connector over the simulated provider, driven by an MCP client. Skipped while A's files are absent.
 *
 * A's own tests use answers written next to its code. Here the provider was written from issue #60 alone, so a wrong path,
 * permission, body or page key in either one fails.
 */

import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { test } from 'node:test';
import type * as Core from '../../../index.ts';
import { drift } from '../../../evaluation/drift.ts';
import type { JsonRecord } from '../../../mcp/server.ts';
import { McpServer } from '../../../mcp/server.ts';
import { SCENARIOS } from '../../../simulator/fixtures.ts';
import { SimulatedProvider, type Scenario } from '../../../simulator/provider.ts';
import { ACCOUNT, CANARY, fakeUuid, SCHEMA_SQL, MIGRATION_SQL, ZONE } from '../../../simulator/world.ts';

const root = new URL('../../../', import.meta.url);
const present = existsSync(new URL('transport/invoke.ts', root));
const options = { skip: present ? false : 'Session A is not in this checkout' };
const load = async () => {
  const [core, testing, simulated, host, { Gateway }, { RateAccountant }, { CursorSealer }, { Deadline }] = await Promise.all([
    import('../../../index.ts'), import('../../../testing.ts'), import('../../../simulator/transport.ts'), import('../../../mcp/connector.ts'),
    import('../../../transport/gateway.ts'), import('../../../transport/ratelimit.ts'), import('../../../transport/cursor.ts'), import('../../../transport/clock.ts'),
  ]);
  return { core, testing, simulated, host, Gateway, RateAccountant, CursorSealer, Deadline };
};

const page = { limit: 50 };
const common = (over: object = {}): JsonRecord =>
  ({ requestId: '00000000-0000-4000-8000-000000000001', profile: 'demo-dev', env: 'dev', version: 1, deadlineMs: 5000, ...over });
const digest = 'd'.repeat(64);
/** Digest of `DEMO_PLAN` in Session A's `testing.ts`. */
let planDigest = '';
const apply = (over: object = {}): JsonRecord => common({ planDigest, approvalRef: 'approval-1', idempotencyKey: 'demo-key-00000001', ...over });

interface Setup { scenario?: Scenario; approve?: boolean; ports?: Partial<Core.Ports>; context?: Partial<Core.HostContextInput>; side?: 'a' | 'b' }
async function session({ scenario = SCENARIOS['healthy']!, approve = false, ports: over = {}, context: input = {}, side = 'a' }: Setup = {}) {
  const { core, testing, simulated, host } = await load();
  planDigest = core.digest(testing.DEMO_PLAN);
  const provider = new SimulatedProvider(scenario);
  const clock = simulated.sessionClock();
  const journal = new testing.MemoryJournal();
  const replay = new testing.MemoryReplay();
  const queue = (scope: Core.HandlerScope): Core.ResourceBinding => scope.context.resources.find((r) => r.kind === 'queue')!;
  const handlers: Core.ToolHandlers = approve ? {
    // The smallest change there is. The plan and job logic belongs to Session D.
    cf_apply: async (_, scope) => {
      const { value } = await scope.gateway.read('queues.get', { target: queue(scope) });
      await scope.gateway.mutate('queues.edit', { target: queue(scope), observedDigest: core.digest(value), body: { settings: { delivery_delay: 5 } } });
      return { data: { jobRef: 'job-1', state: 'succeeded', beforeDigest: digest } };
    },
  } : {};
  const policy = new testing.DemoPolicy({ ...(approve ? { approve: 'D' as const, operations: ['queues.edit', 'queues.get'] } : {}) });
  const ports = testing.demoPorts(new simulated.SimulatedTransport(provider), {
    policy, journal, replay, credentials: simulated.simulatedCredentials(provider), handlers, ...over,
  });
  const connector = core.createConnector({ clock, enabledOperations: ['queues.edit'] });
  let context: Core.HostContext | null = simulated.simulatedContext({ ...(approve ? { capabilities: ['R', 'S', 'P', 'D'] as const } : {}), ...input }, side);
  const sent: JsonRecord[] = [];
  const mcp = new McpServer(host.connectorCatalogue(), new host.ConnectorHost({ invoke: connector.invoke, context: () => context, ports, clock }), (m) => sent.push(m), host.CONNECTOR_LIMITS);
  let id = 0;
  const request = async (method: string, params: JsonRecord): Promise<any> => {
    id += 1;
    const own = id;
    await mcp.receive({ jsonrpc: '2.0', id: own, method, params });
    return sent.find((message) => message['id'] === own);
  };
  await request('initialize', { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'test', version: '0' } });
  await mcp.receive({ jsonrpc: '2.0', method: 'notifications/initialized' });
  return {
    provider, journal, replay, policy, mcp, sent, request,
    revoke: () => { context = null; mcp.grantChanged(); },
    call: async (name: string, args: JsonRecord): Promise<any> => (await request('tools/call', { name, arguments: args })).result,
  };
}
const wait = async (condition: () => boolean): Promise<void> => {
  for (let n = 0; n < 200 && !condition(); n += 1) await new Promise((resolve) => setTimeout(resolve, 5));
  assert.ok(condition(), 'the condition was not reached');
};

test('A: its register and the simulator describe the same 85 operations', options, async () => {
  const { core } = await load();
  const protocols = new Set(['billing.usage.get', 'wrangler.release.evidence', 'r2.objects.list']);
  const rows = [...core.OPERATIONS.values()].filter((o) => o.audience === 'rest' && !protocols.has(o.id));
  assert.equal(rows.length, 85);
  assert.deepEqual(drift(rows), { missing: [], unknown: [], permission: [] });
});

test('A: each of its request builders and parsers works against the simulator', options, async (t) => {
  const { core, testing, simulated, Gateway, RateAccountant, CursorSealer, Deadline } = await load();
  const window = { start: '2025-12-31T00:00:00Z', end: '2026-01-01T00:00:00Z' };
  const PATH: Readonly<Record<string, string>> = { version_id: fakeUuid('a:v3'), deployment_id: fakeUuid('a:deploy-v3'), setting_id: 'min_tls_version', ruleset_phase: 'http_request_firewall_custom' };
  const BODY: Readonly<Record<string, Core.Json>> = {
    'd1.query.read': { sql: SCHEMA_SQL }, 'd1.query.write': { sql: MIGRATION_SQL },
    'workers.telemetry.query': { queryId: 'events', timeframe: { from: Date.parse(window.start), to: Date.parse(window.end) } },
    'workers.versions.create': { metadata: { main_module: 'index.js' } },
    'workers.deployments.create': { strategy: 'percentage', versions: [{ version_id: fakeUuid('a:v2'), percentage: 100 }] },
    'workers.settings.edit': { settings: { logpush: true } },
    'workers.secrets.put': { name: 'SIGNING_KEY', text: 'synthetic-value', type: 'secret_text' },
    'workers.routes.create': { pattern: 'zone-a.example/new/*', script: 'worker-a' },
    'workers.routes.update': { pattern: 'zone-a.example/api/*', script: 'worker-a' },
    'workers.domains.put': { hostname: 'new.zone-a.example', service: 'worker-a', zone_id: ZONE.a },
    'd1.databases.create': { name: 'db-new' }, 'd1.databases.edit': { read_replication: { mode: 'auto' } },
    'r2.buckets.create': { name: 'bucket-new' }, 'kv.namespaces.create': { title: 'kv-new' }, 'kv.namespaces.update': { title: 'kv-renamed' },
    'queues.create': { queue_name: 'queue-new' }, 'queues.edit': { settings: { delivery_delay: 5 } }, 'queues.consumers.create': { type: 'worker', script_name: 'worker-b' },
    'dns.records.create': { type: 'TXT', name: 'new.zone-a.example', content: 'synthetic', ttl: 300 }, 'dns.records.edit': { type: 'TXT', name: 'www.zone-a.example', content: 'synthetic', ttl: 300 },
    'zones.settings.edit': { value: '1.2' }, 'zones.rulesets.update': { rules: [] }, 'accounts.rulesets.update': { rules: [] },
    'access.apps.update': { type: 'self_hosted', domain: 'admin.zone-a.example' }, 'access.policies.update': { name: 'staff', decision: 'allow', include: [] },
    'graphql.workers.invocations': window, 'graphql.d1.analytics': window, 'graphql.zones.firewall_events': window,
  };
  const KIND: Readonly<Record<string, string>> = {
    script_name: 'worker', external_script_id: 'worker', project_name: 'pages_project', database_id: 'd1_database', bucket_name: 'r2_bucket', namespace_id: 'kv_namespace',
    queue_id: 'queue', dns_record_id: 'dns_record', route_id: 'worker_route', app_id: 'access_app', policy_id: 'access_policy',
  };
  const PROTOCOL: Readonly<Record<string, string>> = { 'graphql.workers.invocations': 'worker', 'graphql.d1.analytics': 'd1_database', 'graphql.zones.firewall_events': 'zone', 'r2.objects.list': 'r2_bucket' };
  // Open finding for Session A. The SDK writes nested values as `metadata[main_module]` form fields, and its own text asks for
  // one JSON part. Whether the live API takes the bracket form is not known. Remove an entry when the builder changes.
  const MISMATCH = new Set(['workers.versions.create', 'workers.settings.edit']);
  const context = simulated.simulatedContext({ capabilities: ['R', 'S', 'P', 'D', 'H', 'X'] });
  for (const operation of core.OPERATIONS.values()) {
    if (operation.state === 'unavailable' || operation.audience === 'wrangler') continue;
    await t.test(operation.id, async () => {
      const provider = new SimulatedProvider(SCENARIOS['healthy']!);
      // A change needs a read of the present state first. Which one is the handler's business; any will do here.
      const operations = operation.mutates ? [operation.id, 'queues.list'] : [operation.id];
      const names = [...operation.path.matchAll(/\{(\w+)\}/g)].map((match) => match[1]!);
      const kind = PROTOCOL[operation.id] ?? names.map((name) => name === 'ruleset_id' ? (operation.path.startsWith('/zones') ? 'zone_ruleset' : 'account_ruleset') : KIND[name]).find(Boolean)
        ?? (names.includes('zone_id') ? 'zone' : 'account');
      const target = context.resources.find((r) => r.kind === kind)!;
      const path = Object.fromEntries(names.filter((name) => name in PATH).map((name) => [name, operation.id === 'pages.deployments.get' ? fakeUuid('a:pages-deploy') : PATH[name]!]));
      const clock = simulated.sessionClock();
      const terms = { nonce: 'nonce-0123456789abcdef', expiresAtMs: clock.now() + 60_000, maxCostUnits: 64 };
      const deadline = new Deadline(clock, 5000);
      const gateway = new Gateway({
        context, operations, clock, deadline, rates: new RateAccountant(), sealer: new CursorSealer(new Uint8Array(32)), cursorBinding: digest,
        authorization: { decision: 'allow', policyRevision: 'policy-1', authorizationRef: 'authz-1', operations, ...terms, approval: { ref: 'approval-1', approver: 'human-a', privilege: 'X', subjectDigest: digest, ...terms } },
        enabledOperations: new Set([operation.id]), quarantined: new Set(),
        ports: testing.demoPorts(new simulated.SimulatedTransport(provider), { credentials: simulated.simulatedCredentials(provider) }),
      });
      const required = Object.fromEntries(operation.requiredQuery.map((name) => [name, name === 'since' ? '2025-12-30' : name === 'before' ? '2026-01-02' : name === 'account.id' ? ACCOUNT.a : '1']));
      const input = { target, path, query: required, ...(operation.id in BODY ? { body: BODY[operation.id]! } : {}) };
      const change = { ...input, observedDigest: digest };
      try {
        if (operation.mutates) {
          await assert.rejects(gateway.mutate(operation.id, change), { reason: 'state_not_read' });
          await gateway.list('queues.list', { target }, page, (item) => ({ key: JSON.stringify(item), value: item }));
        }
        if (MISMATCH.has(operation.id)) {
          await assert.rejects(gateway.mutate(operation.id, change), { reason: 'provider_rejected' });
          assert.equal(provider.effects.length, 0);
          return;
        }
        if (operation.mutates) {
          await gateway.mutate(operation.id, change);
          assert.equal(provider.effects.length, 1);
        } else if (operation.paging.mode !== 'none' || (operation.id.endsWith('.list') && operation.audience === 'rest')) {
          const { items } = await gateway.list(operation.id, input, page, (item) => ({ key: JSON.stringify(item), value: item }));
          assert.ok(items.length >= (operation.id === 'containers.applications.list' ? 0 : 1), 'the list is empty');
        } else {
          assert.ok((await gateway.read(operation.id, input)).value !== null);
          assert.equal(provider.effects.length, 0);
        }
      } finally { deadline.end(); }
      assert.deepEqual(provider.refusals, []);
      assert.ok(provider.calls.every((call) => call.status === 200), JSON.stringify(provider.calls));
    });
  }
});

test('A: an MCP client lists only the tools it can use, with the published schemas', options, async () => {
  const { host } = await load();
  assert.equal(host.connectorCatalogue().length, 18);
  const names = async (setup: Setup): Promise<string[]> => (await (await session(setup)).request('tools/list', {})).result.tools.map((tool: any) => tool.name);
  assert.deepEqual(await names({}), ['cf_capabilities', 'cf_verify_identity', 'cf_list', 'cf_inspect']);
  assert.deepEqual(await names({ context: { capabilities: ['R'] } }), ['cf_capabilities', 'cf_list', 'cf_inspect']);
  assert.ok((await names({ approve: true })).includes('cf_apply'));
});

test('A: a read goes from the client to the provider and back with a receipt and no secret', options, async () => {
  const s = await session();
  const inspected = await s.call('cf_inspect', common({ ref: 'worker-a', view: 'bindings' }));
  assert.equal(inspected.isError, false, JSON.stringify(inspected.structuredContent));
  const { data, integration, auditId } = inspected.structuredContent;
  assert.deepEqual(data.edges, [{ from: 'worker-a', to: 'queue-a', relation: 'produces_to' }]);
  assert.equal(integration, 'mock');
  assert.equal(auditId, 'audit-2');
  assert.deepEqual(s.journal.records.map((r) => [r.phase, r.outcome]), [['decision', 'started'], ['outcome', 'ok']]);
  assert.deepEqual(s.journal.records[1]!.operations, ['workers.settings.get']);
  for (const kind of ['worker', 'queue', 'd1_database', 'zone', 'dns_record']) {
    const listed = await s.call('cf_list', common({ kind, page, ...(kind === 'dns_record' ? { parentRef: 'zone-a' } : {}) }));
    assert.equal(listed.structuredContent.data?.resources.length, 1, `${kind}: ${JSON.stringify(listed.structuredContent)}`);
  }
  const everything = JSON.stringify([s.sent, s.journal.records]);
  for (const secret of [CANARY, ACCOUNT.a, ZONE.a, 'Bearer ']) assert.ok(!everything.includes(secret), secret);
});

test('A: refused calls reach no provider and each one is recorded', options, async (t) => {
  const cases: readonly [string, Setup, string, JsonRecord, string, string][] = [
    ['a foreign handle', {}, 'cf_inspect', common({ ref: 'worker-b', view: 'summary' }), 'denied', 'resource_not_assigned'],
    ['an unknown handle', {}, 'cf_inspect', common({ ref: 'worker-z', view: 'summary' }), 'denied', 'resource_not_assigned'],
    ['another environment', {}, 'cf_list', common({ kind: 'worker', page, env: 'prod' }), 'denied', 'profile_mismatch'],
    ['a capability it lacks', { context: { capabilities: ['R'] } }, 'cf_verify_identity', common(), 'denied', 'capability_missing'],
    ['an extra field', {}, 'cf_list', common({ kind: 'worker', page, accountId: ACCOUNT.b }), 'invalid', 'request_malformed'],
    ['a change without approval', { approve: true, ports: {} }, 'cf_apply', apply(), 'denied', 'approval_required'],
  ];
  for (const [name, setup, tool, input, code, reason] of cases) {
    await t.test(name, async () => {
      const { testing } = await load();
      const s = await session(code === 'denied' && reason === 'approval_required' ? { ...setup, ports: { policy: new testing.DemoPolicy({ operations: ['queues.edit'] }) } } : setup);
      const result = await s.call(tool, input);
      assert.equal(result.isError, true);
      assert.deepEqual([result.structuredContent.error.code, result.structuredContent.error.reason], [code, reason]);
      assert.equal(s.provider.calls.length, 0);
      assert.deepEqual(s.journal.records.map((r) => [r.outcome, r.reason]), [[code, reason]]);
      assert.equal(result.structuredContent.auditId, 'audit-1');
    });
  }
  const s = await session();
  s.revoke();
  const revoked = await s.call('cf_list', common({ kind: 'worker', page }));
  assert.equal(revoked.structuredContent.error.code, 'denied');
  assert.equal(s.provider.calls.length, 0);
  assert.equal(s.journal.records.at(-1)!.actor, 'agent-a');
});

test('A: an approved change happens once, also when it is asked for again', options, async () => {
  const s = await session({ approve: true });
  const first = await s.call('cf_apply', apply());
  assert.equal(first.isError, false, JSON.stringify(first.structuredContent));
  const again = await s.call('cf_apply', apply({ requestId: '00000000-0000-4000-8000-000000000002' }));
  assert.deepEqual(again.structuredContent.data, first.structuredContent.data);
  assert.deepEqual(s.provider.effects.map((e) => [e.operation, e.complete]), [['storage_change.patch.queues', true]]);
  assert.equal((await s.call('cf_apply', apply({ approvalRef: 'approval-2' }))).structuredContent.error.code, 'conflict');
});

test('A: a change with an unclear outcome is unknown, not retryable, and never sent again', options, async (t) => {
  // `timeout` is a regression: at 70d6026 the deadline released the key, and a repeat sent the change twice.
  for (const kind of ['lost_acknowledgement', 'partial_apply', 'malformed', 'wrong_type', 'connection_reset', 'server_error', 'timeout'] as const) {
    await t.test(kind, async () => {
      const s = await session({ approve: true, scenario: { name: kind, seed: 1, faults: [{ kind, operation: 'storage_change.patch.queues' }] } });
      const input = apply(kind === 'timeout' ? { deadlineMs: 150 } : {});
      const { error } = (await s.call('cf_apply', input)).structuredContent;
      assert.deepEqual([error.code, error.retryable], ['unknown_effect', false]);
      assert.deepEqual([...s.replay.entries.values()].map((entry) => entry.state), ['unknown']);
      const { error: repeated } = (await s.call('cf_apply', { ...input, deadlineMs: 5000 })).structuredContent;
      assert.equal(repeated.reason, 'mutation_outcome_unknown');
      assert.equal(s.provider.calls.filter((call) => call.operation === 'storage_change.patch.queues').length, 1, 'the change was sent twice');
      assert.ok(s.journal.records.some((r) => r.phase === 'outcome' && r.outcome === 'unknown_effect'));
    });
  }
  await t.test('cancelled by the client', async () => {
    const s = await session({ approve: true, scenario: { name: 'timeout', seed: 1, faults: [{ kind: 'timeout', operation: 'storage_change.patch.queues' }] } });
    const running = s.mcp.receive({ jsonrpc: '2.0', id: 'x', method: 'tools/call', params: { name: 'cf_apply', arguments: apply() } });
    await wait(() => s.provider.calls.length === 2);
    await s.mcp.receive({ jsonrpc: '2.0', method: 'notifications/cancelled', params: { requestId: 'x' } });
    await running;
    assert.ok(!s.sent.some((message) => message['id'] === 'x'), 'a cancelled request has no response');
    assert.deepEqual([...s.replay.entries.values()].map((entry) => entry.state), ['unknown']);
    assert.equal(s.journal.records.at(-1)!.outcome, 'unknown_effect');
  });
});

test('A: provider faults on a read give the right public code', options, async (t) => {
  const cases: readonly [Scenario, string, string][] = [
    [{ name: 'throttled', seed: 1, faults: [{ kind: 'rate_limited', operation: '*', times: 9 }] }, 'rate_limited', 'rate_limited'],
    [{ name: 'expired', seed: 1, faults: [{ kind: 'token_expired', operation: '*' }] }, 'denied', 'provider_unauthenticated'],
    [{ name: 'html', seed: 1, faults: [{ kind: 'wrong_type', operation: '*', times: 9 }] }, 'unavailable', 'provider_schema_changed'],
    [{ name: 'no result', seed: 1, faults: [{ kind: 'missing_result', operation: '*', times: 9 }] }, 'unavailable', 'provider_schema_changed'],
    [{ name: 'hang', seed: 1, faults: [{ kind: 'timeout', operation: '*' }] }, 'timeout', 'deadline_exceeded'],
    [SCENARIOS['removed_role']!, 'denied', 'provider_forbidden'],
  ];
  for (const [scenario, code, reason] of cases) {
    await t.test(scenario.name, async () => {
      const s = await session({ scenario });
      const removed = scenario.name === 'removed_role';
      const { error } = (await s.call('cf_list', common({ kind: removed ? 'dns_record' : 'worker', page, deadlineMs: 1500, ...(removed ? { parentRef: 'zone-a' } : {}) }))).structuredContent;
      assert.deepEqual([error?.code, error?.reason], [code, reason]);
      assert.equal(s.journal.records.at(-1)!.outcome, code);
    });
  }
  await t.test('one passing fault is retried', async () => {
    const s = await session({ scenario: SCENARIOS['server_error']! });
    assert.equal((await s.call('cf_list', common({ kind: 'worker', page }))).structuredContent.status, 'ok');
    assert.equal(s.provider.calls.length, 2);
  });
});

test('A: withdrawing the policy during a call stops it before the next request', options, async () => {
  const s = await session();
  s.policy.revoked = true;
  assert.equal((await s.call('cf_list', common({ kind: 'worker', page }))).structuredContent.error.reason, 'scope_revoked');
  assert.equal(s.provider.calls.length, 0);
});
