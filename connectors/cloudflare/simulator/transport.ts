/**
 * The simulated provider behind Session A's transport and credential ports. Everything made with it is a mock.
 *
 * Needs Session A's contracts. The credential port issues one token per permission, limited to the caller's own accounts
 * and zones, so a wrong permission or a foreign resource is refused by the provider and not only by the connector.
 */

import { createHostContext } from '../contracts/v1/index.ts';
import type { Clock, CredentialPort, HostContext, HostContextInput, ProviderRequest, ProviderResponse, ResourceBinding, TransportPort } from '../contracts/v1/index.ts';
import { DOCUMENTS } from '../transport/providers/graphql.ts';
import { NoResponse, type SimulatedProvider } from './provider.ts';
import { ACCOUNT, EPOCH, fakeId, fakeUuid, sha256, ZONE, type JsonObject } from './world.ts';

const tokenOf = (value: string | undefined): string =>
  /^(?:Bearer |AWS4-HMAC-SHA256 Credential=)([\w:.-]+)/.exec(value ?? '')?.[1] ?? '';

export class SimulatedTransport implements TransportPort {
  readonly integration = 'mock' as const;
  readonly provider: SimulatedProvider;

  constructor(provider: SimulatedProvider) {
    this.provider = provider;
    registerDocuments(provider);
  }

  async send(request: ProviderRequest, signal: AbortSignal): Promise<ProviderResponse> {
    const { authorization, ...headers } = request.headers;
    const answer = await this.provider.send({
      method: request.method, url: request.url, token: tokenOf(authorization), headers, signal, ...(request.body ? { body: request.body } : {}),
    });
    const body = async function* (): AsyncGenerator<Uint8Array> {
      yield answer.body;
      if (answer.delivery === 'interrupted') throw new NoResponse('response body interrupted');
      if (answer.delivery === 'stalled') {
        signal.throwIfAborted();
        await new Promise<never>((_, reject) => signal.addEventListener('abort', () => reject(signal.reason), { once: true }));
      }
    };
    return { status: answer.status, headers: answer.headers, body: body() };
  }
}

/** Synthetic rows for the three fixed documents. Each side has its own numbers, so a mix-up is visible. */
function registerDocuments(provider: SimulatedProvider): void {
  const hours = [2, 1];
  const time = (hour: number): string => new Date(EPOCH - hour * 3_600_000).toISOString().replace('.000Z', 'Z');
  const within = (at: string, { start, end }: JsonObject): boolean => at >= String(start) && at < String(end);
  const rows: Readonly<Record<string, (variables: JsonObject) => readonly JsonObject[]>> = {
    'graphql.workers.invocations': (v) => (v['scriptName'] !== 'worker-a' ? [] : hours.map(time).filter((at) => within(at, v)).map((datetime) => ({
      sum: { requests: v['tag'] === ACCOUNT.a ? 600 : 7, errors: v['tag'] === ACCOUNT.a ? 6 : 0, subrequests: 0 },
      avg: { sampleInterval: 1 }, quantiles: { cpuTimeP50: 900, cpuTimeP99: 4200 }, dimensions: { datetime, status: 'success' },
    }))),
    'graphql.d1.analytics': (v) => (v['databaseId'] !== fakeUuid('a:db') || v['tag'] !== ACCOUNT.a ? [] : [{
      sum: { readQueries: 40, writeQueries: 4, rowsRead: 900, rowsWritten: 12 }, dimensions: { date: '2025-12-31' },
    }]),
    'graphql.zones.firewall_events': (v) => hours.map(time).filter((at) => within(at, v)).map((datetime) => ({ action: 'block', source: 'firewallCustom', datetime })),
  };
  for (const [id, document] of Object.entries(DOCUMENTS)) {
    const resolve = rows[id];
    if (!resolve) continue; // a new document has no fixture yet, and the provider refuses it
    provider.world.graphql.set(sha256(document.text), {
      scope: document.scope,
      resolve: (variables) => ({ viewer: { [document.scope === 'zone' ? 'zones' : 'accounts']: [{ [document.node]: resolve(variables) }] } }),
    });
  }
}

/** Tokens hold exactly one permission. The connector never sees how they are made. */
export function simulatedCredentials(provider: SimulatedProvider): CredentialPort {
  return {
    headersFor: async (context, { request, permission }) => {
      const scope = (key: 'accountId' | 'zoneId'): string[] => [...new Set(context.resources.map((r) => r[key]).filter((id) => id !== null))];
      const accounts = scope('accountId');
      const zones = scope('zoneId');
      const kind = new URL(request.url).pathname.startsWith('/client/v4/user/') ? 'user' : 'account';
      const token = provider.issueToken(sha256(JSON.stringify([kind, permission, accounts, zones])).slice(0, 24), { permissions: [permission], accounts, zones, kind });
      if (request.audience !== 'r2-s3') return { authorization: `Bearer ${token}` };
      return { authorization: `AWS4-HMAC-SHA256 Credential=${token}/20260101/auto/s3/aws4_request, SignedHeaders=host, Signature=simulated`, 'x-amz-date': '20260101T000000Z' };
    },
  };
}

/** Host-side handles for one side of the synthetic world. */
export function simulatedResources(side: 'a' | 'b' = 'a'): readonly ResourceBinding[] {
  const id = (name: string): string => fakeId(`${side}:${name}`);
  const uuid = (name: string): string => fakeUuid(`${side}:${name}`);
  const bind = (kind: ResourceBinding['kind'], label: string, nativeId: string, over: Partial<ResourceBinding> = {}): ResourceBinding => ({
    ref: `${label.replaceAll('.', '-')}-${side}`, kind, label, nativeId, revision: null, profile: 'demo-dev', env: 'dev', parentRef: `account-${side}`,
    accountId: ACCOUNT[side], zoneId: null, ...over,
  });
  const zoned = { zoneId: ZONE[side], parentRef: `zone-${side}` };
  return [
    bind('account', 'account', ACCOUNT[side], { parentRef: null }),
    bind('zone', 'zone', ZONE[side], { zoneId: ZONE[side] }),
    bind('worker', 'worker', 'worker-a', { otherIds: { external_script_id: id('tag') } }),
    bind('pages_project', 'pages', 'pages-a'),
    bind('d1_database', 'database', uuid('db')),
    bind('r2_bucket', 'bucket', 'bucket-a'),
    bind('kv_namespace', 'kv-store', id('kv')),
    bind('queue', 'queue', id('queue'), { otherIds: { name: 'queue-a' } }),
    bind('dns_record', 'dns-www', id('dns-www'), zoned),
    bind('worker_route', 'route', id('route'), zoned),
    bind('zone_ruleset', 'waf', id('waf'), zoned),
    bind('account_ruleset', 'account-waf', id('acl')),
    bind('access_app', 'admin-app', uuid('app')),
    bind('access_policy', 'staff-policy', uuid('policy')),
  ];
}

export function simulatedContext(over: Partial<HostContextInput> = {}, side: 'a' | 'b' = 'a'): HostContext {
  return createHostContext({
    principal: { kind: 'agent', alias: `agent-${side}` }, project: `demo-${side}`, assignments: [{ profile: 'demo-dev', env: 'dev' }],
    capabilities: ['R', 'S', 'P'], policyRevision: 'policy-1', lease: { id: 'lease-1', fencingToken: 1, expiresAtMs: EPOCH + 3_600_000 },
    vaultBinding: `vault-${side}`, resources: simulatedResources(side), ...over,
  });
}

/** Real waiting on a synthetic date: sessions start at the world's epoch, and timers run in real time. */
export function sessionClock(): Clock {
  const started = performance.now();
  return {
    now: () => Math.floor(EPOCH + performance.now() - started),
    random: () => 0.5,
    after: (ms, callback) => {
      const timer = setTimeout(callback, ms);
      return () => clearTimeout(timer);
    },
  };
}
