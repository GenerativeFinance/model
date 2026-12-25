/** The stand-in connector as a subject of the acceptance suite, through the real MCP server. */

import { McpServer, type JsonRecord } from '../../../mcp/server.ts';
import type { Subject } from '../../../evaluation/suite.ts';
import type { Scenario } from '../../../simulator/provider.ts';
import { ACCOUNT, fakeUuid, ZONE } from '../../../simulator/world.ts';
import { CATALOGUE } from './catalogue.ts';
import { ReferenceConnector } from './connector.ts';

const COLLECTION: Readonly<Record<string, readonly [string, string]>> = {
  account: ['accounts', 'name'], zone: ['zones', 'name'], worker: ['scripts', 'id'], route: ['routes', 'pattern'], domain: ['domains', 'hostname'], pages: ['pages', 'name'],
  d1: ['d1', 'name'], r2: ['r2', 'name'], kv: ['kv', 'title'], queue: ['queues', 'queue_name'], durable_object: ['durable_objects', 'name'], vectorize: ['vectorize', 'name'],
  ai_model: ['ai_models', 'name'], ai_gateway: ['ai_gateways', 'id'], workflow: ['workflows', 'name'], container: ['containers', 'name'], dns: ['dns', 'name'],
  zone_setting: ['zone_settings', 'id'], ruleset: ['zone_rulesets', 'name'], access_app: ['access_apps', 'name'], access_policy: ['access_policies', 'name'], gateway_rule: ['gateway_rules', 'name'],
};

export async function subjectOf(connector: ReferenceConnector, change: (envelope: any, tool: string) => any = (envelope) => envelope): Promise<Subject> {
  let sent: any = null;
  let id = 0;
  const server = new McpServer(CATALOGUE, connector, (message) => { sent = message; });
  await server.receive({ jsonrpc: '2.0', id: 'init', method: 'initialize', params: { protocolVersion: '2025-11-25' } });
  await server.receive({ jsonrpc: '2.0', method: 'notifications/initialized' });
  const full = connector.profile;
  const limited = { ...full, kinds: ['worker'], tools: ['cf_list', 'cf_capabilities'] };
  const rows = (kind: string) => connector.provider.world.collections.get(COLLECTION[kind]![0])!.filter((r) => r.account === ACCOUNT.a);
  const find = (kind: string, label: string) => rows(kind).find((r) => r.body[COLLECTION[kind]![1]] === label)!;
  const { ReferenceConnector: Other } = await import('./connector.ts');
  const theirs = new Other({ name: 'other', seed: 1 }, { principal: 'agent:b', account: ACCOUNT.b, zone: ZONE.b });
  const subject: Subject = {
    integration: 'mock',
    async call(caller, tool, input) {
      connector.profile = caller === 'limited' ? limited : full;
      connector.revoked = caller === 'revoked';
      await server.receive({ jsonrpc: '2.0', id: (id += 1), method: 'tools/call', params: { name: tool, arguments: input } });
      connector.profile = full;
      connector.revoked = false;
      return change(sent.result.structuredContent, tool);
    },
    labels: (kind) => rows(kind).map((r) => String(r.body[COLLECTION[kind]![1]])),
    counters: () => ({ calls: connector.provider.calls.length, effects: connector.provider.effects.length, receipts: connector.audit.length }),
    foreignRefs: () => ['worker', 'd1', 'dns', 'zone'].map((kind) => theirs.refFor(kind, 'worker-a')),
    async approved(action, kind, label, desired) {
      const ref = connector.refFor(kind, find(kind, label).id, label);
      const plan = await subject.call('member', 'cf_plan', { requestId: '00000000-0000-4000-8000-000000000002', profile: full.alias, env: full.env, version: 1, deadlineMs: 5000, ref, action, desiredDigest: connector.store(desired as any), baseDigest: await connector.baseDigest(ref) });
      const { planDigest } = plan.data;
      const tool = action === 'deploy' ? 'cf_deploy' : action === 'rollback' ? 'cf_rollback' : 'cf_apply';
      const input: JsonRecord = { planDigest, approvalRef: connector.approve(planDigest, tool), idempotencyKey: `suite-${planDigest.slice(0, 20)}` };
      return { tool, input: { ...input, ...(tool === 'cf_deploy' ? { bundleDigest: planDigest } : tool === 'cf_rollback' ? { versionRef: 've_00000001' } : {}) } };
    },
    drift(kind, label, edit) { const r = find(kind, label); r.body = { ...r.body, ...edit } as any; },
    current(kind, label) {
      if (kind !== 'worker') return find(kind, label)?.body as any;
      const last = connector.provider.world.collections.get('deployments')!.filter((r) => r.account === ACCOUNT.a && r.parent === label).at(-1)!;
      return { strategy: 'percentage', versions: last.body['versions'] };
    },
    release: (version) => ({ strategy: 'percentage', versions: [{ version_id: fakeUuid(`a:${version}`), percentage: 100 }] }),
  };
  return subject;
}

export const reference = (scenario: Scenario): Promise<Subject> => subjectOf(new ReferenceConnector(scenario));
