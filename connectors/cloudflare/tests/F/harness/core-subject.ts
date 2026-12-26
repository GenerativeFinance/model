/**
 * Session A's connector, with the handlers of Sessions C and E where they are present, as a subject of the acceptance suite.
 * The suite speaks the stand-in's words, so this file translates names. It is loaded only where Session A is present.
 *
 * Its policy and journal are Session A's demo parts. Session B's policy is tested in `integration/full-stack.test.ts`.
 */

import { existsSync } from 'node:fs';
import type { Subject } from '../../../evaluation/suite.ts';
import type { ResourceBinding } from '../../../index.ts';
import { peerHandlers } from '../../../mcp/handlers.ts';
import { offeredWithoutProfile } from '../../../mcp/offer.ts';
import { McpServer, type JsonRecord } from '../../../mcp/server.ts';
import { SimulatedProvider, type Scenario } from '../../../simulator/provider.ts';
import { ACCOUNT, ZONE } from '../../../simulator/world.ts';

const root = new URL('../../../', import.meta.url);
const load = (path: string): Promise<any> => import(new URL(path, root).href);
export const corePresent = existsSync(new URL('transport/invoke.ts', root));

/** Kind of Session A: collection of the simulator, field with the identifier in lists, field with the label. */
const KIND: Readonly<Record<string, readonly [string, string, string]>> = {
  account: ['accounts', 'id', 'name'], zone: ['zones', 'id', 'name'], registration: ['registrations', 'domain_name', 'domain_name'], worker: ['scripts', 'id', 'id'],
  worker_domain: ['domains', 'id', 'hostname'], worker_route: ['routes', 'id', 'pattern'], pages_project: ['pages', 'name', 'name'], d1_database: ['d1', 'uuid', 'name'],
  r2_bucket: ['r2', 'name', 'name'], kv_namespace: ['kv', 'id', 'title'], queue: ['queues', 'queue_id', 'queue_name'], do_namespace: ['durable_objects', 'id', 'name'],
  vectorize_index: ['vectorize', 'name', 'name'], ai_model: ['ai_models', 'id', 'name'], ai_gateway: ['ai_gateways', 'id', 'id'], workflow: ['workflows', 'name', 'name'],
  container: ['containers', 'id', 'name'], dns_record: ['dns', 'id', 'name'], zone_ruleset: ['zone_rulesets', 'id', 'name'], account_ruleset: ['account_rulesets', 'id', 'name'],
  access_app: ['access_apps', 'id', 'name'], access_policy: ['access_policies', 'id', 'name'], gateway_rule: ['gateway_rules', 'id', 'name'], api_operation: ['api_operations', 'operation_id', 'endpoint'],
};
export const CORE_KINDS = Object.keys(KIND);
/** The register holds these lists back, because the permission for them is not confirmed. */
export const HELD_KINDS = ['account', 'registration', 'container'];
const ZONED = new Set(['worker_route', 'dns_record', 'zone_ruleset', 'api_operation']);
const RENAMED: Readonly<Record<string, string>> = { d1: 'd1_database', dns: 'dns_record' };

function translate(input: any): JsonRecord {
  const { kind, window, profile, ...rest } = input;
  const own = RENAMED[kind] ?? kind;
  const whole = (at: string): string => at.replace('.000Z', 'Z');
  const handle = (text: string): string => text.replaceAll('_', '-');
  return {
    ...rest, profile: profile === 'demo-gefi' ? 'demo-dev' : profile,
    ...(kind ? { kind: own, ...(ZONED.has(own) ? { parentRef: 'zone-a' } : {}) } : {}),
    ...(window ? { window: { start: whole(window.from), end: whole(window.to) } } : {}),
    ...(rest.approvalRef ? { approvalRef: handle(rest.approvalRef) } : {}), ...(rest.jobRef ? { jobRef: handle(rest.jobRef) } : {}),
    ...(rest.view === 'versions' ? { view: 'summary' } : {}), // Session A has no such view
    ...(rest.expectedRevision ? { expectedRevision: '0'.repeat(64) } : {}),
  };
}

export interface CoreSubject extends Subject { readonly reasons: Map<string, number> }

export async function core(scenario: Scenario): Promise<CoreSubject> {
  const [api, testing, transport, mcp] = await Promise.all(['index.ts', 'testing.ts', 'simulator/transport.ts', 'mcp/connector.ts'].map(load));
  const provider = new SimulatedProvider(scenario);
  const rows = (kind: string, side: 'a' | 'b') => (provider.world.collections.get(KIND[kind]![0]) ?? []).filter((r) => r.account === ACCOUNT[side]);
  /** Everything of one side is assigned to its project. */
  const assigned = (side: 'a' | 'b'): ResourceBinding[] => CORE_KINDS.flatMap((kind) => rows(kind, side).map((row, n): ResourceBinding => {
    const [, id, label] = KIND[kind]!;
    const base = kind === 'account' || kind === 'zone' ? kind : `${kind.replaceAll('_', '-')}-${n}`;
    const zone = kind === 'zone' || ZONED.has(kind);
    return {
      ref: `${base}-${side}`, kind: kind as ResourceBinding['kind'], label: String(row.body[label]), nativeId: String(row.body[id]), revision: null, profile: 'demo-dev', env: 'dev',
      parentRef: kind === 'account' ? null : ZONED.has(kind) ? `zone-${side}` : `account-${side}`, accountId: ACCOUNT[side], zoneId: zone ? ZONE[side] : null,
    };
  }));
  const clock = transport.sessionClock();
  const journal = new testing.MemoryJournal();
  const handlers = await peerHandlers({ project: 'demo-a', profile: 'demo-dev', env: 'dev', side: 'a' }, scenario);
  const ports = testing.demoPorts(new transport.SimulatedTransport(provider), { journal, handlers, credentials: transport.simulatedCredentials(provider) });
  const connector = api.createConnector({ clock });
  const full = transport.simulatedContext({ resources: assigned('a') });
  const contexts: Readonly<Record<string, unknown>> = { member: full, limited: transport.simulatedContext({ resources: assigned('a'), capabilities: [] }), revoked: null };
  let context = contexts['member'];
  const sent = new Map<unknown, any>();
  const server = new McpServer(mcp.connectorCatalogue(), new mcp.ConnectorHost({ invoke: connector.invoke, context: () => context, offered: () => offeredWithoutProfile(context as never, handlers), ports, clock }), (m: any) => sent.set(m.id, m), mcp.CONNECTOR_LIMITS);
  await server.receive({ jsonrpc: '2.0', id: 'init', method: 'initialize', params: { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'suite', version: '0' } } });
  await server.receive({ jsonrpc: '2.0', method: 'notifications/initialized' });
  let id = 0;
  const reasons = new Map<string, number>();
  const absent = (): never => { throw new Error('not_run: changes need the policy of Session B, see stack.ts'); };
  return {
    integration: 'mock', reasons,
    async call(caller, tool, input) {
      const own = (id += 1);
      // The server is told nothing. It has to ask again for each call.
      context = contexts[caller];
      await server.receive({ jsonrpc: '2.0', id: own, method: 'tools/call', params: { name: tool, arguments: translate(input) } });
      const answer = sent.get(own).result.structuredContent;
      sent.delete(own);
      if (answer.status === 'error') reasons.set(answer.error.reason, (reasons.get(answer.error.reason) ?? 0) + 1);
      const { nextCursor } = answer.coverage ?? {};
      return answer.data?.resources ? { ...answer, data: { ...answer.data, nextCursor } } : answer;
    },
    labels: (kind) => rows(kind, 'a').map((r) => String(r.body[KIND[kind]![2]])),
    // A call is closed by its outcome record, or by the one record of a refusal that came before any work.
    counters: () => ({
      calls: provider.calls.length, effects: provider.effects.length,
      receipts: journal.records.filter((r: any) => r.phase === 'outcome' || r.decision === 'deny').length,
    }),
    foreignRefs: () => assigned('b').map((r) => r.ref),
    approved: absent, drift: absent, current: absent, release: absent,
  };
}
