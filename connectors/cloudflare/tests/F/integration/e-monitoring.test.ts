/**
 * Session E's handlers behind Session A's `invoke`, the MCP server and the simulated provider. Its own tests answer with
 * hand-written replies; here the provider is written from the operation register instead. integration: mock
 */

import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { test } from 'node:test';
import type * as Core from '../../../index.ts';
import { offeredWithoutProfile } from '../../../mcp/offer.ts';
import { McpServer, type JsonRecord } from '../../../mcp/server.ts';
import { SCENARIOS } from '../../../simulator/fixtures.ts';
import { SimulatedProvider } from '../../../simulator/provider.ts';
import { ACCOUNT, CANARY, EPOCH } from '../../../simulator/world.ts';

const root = new URL('../../../', import.meta.url);
const missing = ['transport/invoke.ts', 'metrics/connector.ts'].filter((path) => !existsSync(new URL(path, root)));
const options = { skip: missing.length ? `not in this checkout: ${missing.join(', ')}` : false };
const load = (path: string): Promise<any> => import(new URL(path, root).href);
const HOUR = 3_600_000;
const iso = (at: number): string => new Date(at).toISOString().replace('.000Z', 'Z');
const window = { start: iso(EPOCH - 3 * HOUR), end: iso(EPOCH) };
const page = { limit: 50 };
const policy = {
  id: 'ready', ref: 'worker-a', availability: { targetBps: 9_900, unavailableErrorBps: 5_000, minimumRequests: 10 }, latency: null, errorBudget: null, dependencies: [],
  freshnessMs: 2 * HOUR, minimumCoverageBps: 1, queue: null, release: null, bindings: [],
};

async function session(scenario = 'healthy') {
  const [core, errors, testing, transport, mcp, { createHandlers }] = await Promise.all(['index.ts', 'contracts/v1/errors.ts', 'testing.ts', 'simulator/transport.ts', 'mcp/connector.ts', 'metrics/connector.ts'].map(load));
  const provider = new SimulatedProvider(SCENARIOS[scenario]!);
  const clock = transport.sessionClock();
  const handlers = createHandlers({ fail: (reason: Core.Reason) => new errors.ConnectorError(reason), checks: new Map([['ready', policy]]) });
  const ports = testing.demoPorts(new transport.SimulatedTransport(provider), { credentials: transport.simulatedCredentials(provider), handlers });
  // Held back by default in the register. This test host turns it on.
  const connector: { readonly invoke: Core.Invoke } = core.createConnector({ clock, enabledOperations: ['graphql.zones.firewall_events'] });
  const context = transport.simulatedContext();
  const sent: any[] = [];
  const server = new McpServer(mcp.connectorCatalogue(), new mcp.ConnectorHost({ invoke: connector.invoke, context: () => context, offered: () => offeredWithoutProfile(context, handlers), ports, clock }), (m) => sent.push(m), mcp.CONNECTOR_LIMITS);
  await server.receive({ jsonrpc: '2.0', id: 0, method: 'initialize', params: { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'test', version: '0' } } });
  await server.receive({ jsonrpc: '2.0', method: 'notifications/initialized' });
  let id = 0;
  const call = async (name: string, input: JsonRecord): Promise<any> => {
    const own = (id += 1);
    await server.receive({ jsonrpc: '2.0', id: own, method: 'tools/call', params: { name, arguments: { requestId: '00000000-0000-4000-8000-000000000001', profile: 'demo-dev', env: 'dev', version: 1, deadlineMs: 5000, ...input } } });
    return sent.find((m) => m.id === own).result.structuredContent;
  };
  return { provider, call };
}
const answered = (r: any): any => { assert.ok(r.status === 'ok' || r.status === 'partial', JSON.stringify(r)); return r.data; };
const reason = (r: any): string => r.error?.reason ?? r.status;

test('metrics carry the numbers of this account, and missing hours are gaps', options, async () => {
  const { call, provider } = await session();
  const requests = await call('cf_metrics', { refs: ['worker-a'], metric: 'requests', window, bucketSeconds: 3600, page });
  assert.deepEqual(answered(requests).samples.map((x: any) => [x.at, x.value]), [[iso(EPOCH - 2 * HOUR), '600'], [iso(EPOCH - HOUR), '600']]);
  assert.equal(requests.status, 'partial');
  assert.ok(requests.coverage.gaps.includes('bucket_not_reported'), 'an hour without a row is not a zero');
  const usage = answered(await call('cf_metrics', { refs: ['database-a'], metric: 'usage', window: { start: '2025-12-31T00:00:00Z', end: iso(EPOCH) }, bucketSeconds: 86_400, page }));
  assert.deepEqual(usage.samples.map((x: any) => [x.unit, x.value]).sort(), [['read_queries', '40'], ['rows_read', '900'], ['rows_written', '12'], ['write_queries', '4']]);
  assert.equal(answered(await call('cf_metrics', { refs: ['zone-a'], metric: 'security', window, bucketSeconds: 3600, page })).samples.length, 2);
  assert.equal(answered(await call('cf_metrics', { refs: ['queue-a'], metric: 'queueDepth', window: { start: window.start, end: iso(EPOCH + HOUR) }, bucketSeconds: 3600, page })).samples.length, 1);
  assert.equal(provider.effects.length, 0);
});

test('health stays unknown without a probe, however good the counts are', options, async () => {
  const { call } = await session();
  const health = answered(await call('cf_health', { ref: 'worker-a', checkId: 'ready', window }));
  assert.deepEqual([health.state, health.reasons], ['unknown', ['probe_probe_unavailable']]);
  assert.equal(reason(await call('cf_health', { ref: 'worker-a', checkId: 'invented', window })), 'resource_not_assigned');
});

test('events lose the provider text, actors and addresses', options, async () => {
  const { call } = await session();
  for (const [category, ref] of [['deployment', 'worker-a'], ['deployment', 'pages-a'], ['audit', 'account-a'], ['security', 'zone-a']] as const) {
    const r = await call('cf_events', { ref, category, window: { start: iso(EPOCH - 24 * HOUR), end: iso(EPOCH) }, page });
    answered(r);
    assert.ok(![CANARY, ACCOUNT.a, '@', '192.0.2.7'].some((secret) => JSON.stringify(r).includes(secret)), category);
  }
});

test('what needs a person, a bill or an export is refused without a request', options, async () => {
  const { call, provider } = await session();
  for (const [tool, input] of [
    ['cf_cost', { refs: ['worker-a'], window, mode: 'reported' }],
    ['cf_events', { ref: 'worker-a', category: 'log', window, page }],
    ['cf_metrics', { refs: ['worker-a'], metric: 'status', window, bucketSeconds: 3600, page }],
  ] as const) assert.equal((await call(tool, input)).status, 'error', tool);
  assert.equal(provider.calls.length, 0);
});

test('a provider fault is an error and never an empty measurement', options, async () => {
  for (const scenario of ['throttling_storm', 'token_expired']) {
    const { call } = await session(scenario);
    assert.equal((await call('cf_metrics', { refs: ['worker-a'], metric: 'requests', window, bucketSeconds: 3600, page })).status, 'error', scenario);
  }
});
