/**
 * First integrated check of issue #48 with Session B's real policy gate:
 * MCP client -> typed call -> validation -> authorization -> adapter -> simulated provider -> redaction -> receipt -> result.
 *
 * Sessions A, C and D are still stand-ins here, so this is integration: mock. It is skipped while B's files are absent.
 */

import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { existsSync } from 'node:fs';
import { test } from 'node:test';
import { unknownPermissions } from '../../../evaluation/drift.ts';
import { McpServer, type CallContext, type Host, type JsonRecord } from '../../../mcp/server.ts';
import { NoResponse, SimulatedProvider, type Scenario } from '../../../simulator/provider.ts';
import { ACCOUNT, CANARY, fakeId, fakeUuid, ZONE } from '../../../simulator/world.ts';
import { CATALOGUE } from '../harness/catalogue.ts';
import { common } from '../harness/connector.ts';

const root = new URL('../../../', import.meta.url);
const present = existsSync(new URL('policy/gate.ts', root));
// Loaded by name at run time, so this file also type-checks where B's files do not exist.
const load = (path: string): Promise<any> => import(new URL(path, root).href);
const options = { skip: present ? false : 'Session B is not in this checkout' };

/** Every reason of B needs one public code of issue #59. A missing entry fails the first test. */
const CODE: Readonly<Record<string, string>> = {
  request_malformed: 'invalid', document_malformed: 'invalid', identifier_malformed: 'invalid', cursor_invalid: 'invalid', operation_unregistered: 'invalid',
  state_changed: 'stale', snapshot_stale: 'stale', plan_expired: 'stale', epoch_stale: 'stale', profile_expired: 'stale',
  approval_consumed: 'conflict', approval_conflict: 'conflict', idempotency_conflict: 'conflict', resource_busy: 'conflict', plan_mismatch: 'conflict', profile_conflict: 'conflict',
  budget_exhausted: 'rate_limited', cost_exceeded: 'rate_limited',
  credential_unavailable: 'unavailable', credential_inactive: 'unavailable', credential_changed: 'unavailable', halted: 'unavailable', settle_time_not_reached: 'unavailable',
  // A release of several steps. `environment_busy` ends by itself; the others need a new plan or a person.
  environment_busy: 'conflict', release_mismatch: 'conflict', step_mismatch: 'conflict', release_stopped: 'conflict', dependency_incomplete: 'conflict', observation_missing: 'stale', steps_invalid: 'invalid',
  clock_moved_backwards: 'internal', integrity_failed: 'internal', restore_target_exists: 'internal', backup_invalid: 'internal', register_required: 'internal', internal: 'internal',
};

async function compose(scenario: Scenario) {
  const [{ Gate }, { Ledger }, { Keyring }, { Cursors }, { digest }, { References, resourceKey, parseProfile }, { Credentials }, { SyntheticVault }, { ceiling }, { REASONS }, world] = await Promise.all(
    ['policy/gate.ts', 'policy/ledger.ts', 'policy/keyring.ts', 'policy/cursor.ts', 'policy/canonical.ts', 'identity/profile.ts', 'identity/credentials.ts', 'identity/vault.ts', 'policy/operations.ts', 'policy/reasons.ts', 'tests/B/world.ts'].map(load));
  const simulated = new SimulatedProvider(scenario);
  const clock = (): number => Math.floor(simulated.now() / 1000);
  const profileOf = (project: string, account: string, zone: string, side: string) => world.profileOf(project, 'dev', (p: any) => {
    p.account.id = account;
    p.zones[0].id = zone;
    const resource = (alias: string, kind: string, id: string, zoned = false) => ({ alias, label: alias, kind, id, zone: zoned ? 'zone-a' : null, access: 'modify' });
    p.resources = [resource('worker-a', 'worker', 'worker-a'), resource('queue-a', 'queue', fakeId(`${side}:queue`)), resource('d1-a', 'd1', fakeUuid(`${side}:db`)), resource('dns-a', 'dns_record', fakeId(`${side}:dns-www`), true)];
  });
  const profile = profileOf('demo-gefi', ACCOUNT.a, ZONE.a, 'a');
  const other = profileOf('demo-two', ACCOUNT.b, ZONE.b, 'b');
  const keyring = new Keyring(world.KEYS);
  const ledger = new Ledger(':memory:', keyring, clock);
  ledger.releaseHalt(world.sign('operator', { contract: 'gefi.cloudflare.halt-release.v1', halt_seq: ledger.status().halt_seq }));
  const vault = new SyntheticVault();
  for (const p of [profile, other]) {
    ledger.activateProfile(world.sign('issuer', p));
    for (const { role, handle } of p.vault) {
      const before = new Set(vault.canaries());
      vault.put({ handle, type: 'account_token', project: p.project, environment: 'dev', role, account: p.account.id, zones: [p.zones[0].id], permissions: [...ceiling(role, 'dev')], not_before: clock() - 60, expires_at: clock() + 86_400 });
      const raw = vault.canaries().find((value: string) => !before.has(value));
      simulated.world.tokens.set(raw, { permissions: new Set(ceiling(role, 'dev')), accounts: new Set([p.account.id]), zones: new Set([p.zones[0].id]), expiresAt: null, kind: 'account', status: 'active' });
    }
  }

  // Stand-in for Sessions A and C: one request per call, no retry, and only the fields that the operation needs.
  const paths: Record<string, (call: any) => string> = {
    'list:worker': (c) => `/accounts/${c.account}/workers/scripts`, 'list:queue': (c) => `/accounts/${c.account}/queues`,
    'inspect:worker': (c) => `/accounts/${c.account}/workers/scripts/${c.id}/settings`, 'inspect:d1': (c) => `/accounts/${c.account}/d1/database/${c.id}`,
    'deploy:worker': (c) => `/accounts/${c.account}/workers/scripts/${c.id}/deployments`, 'observe:worker': (c) => `/accounts/${c.account}/workers/scripts/${c.id}/deployments`,
  };
  const artifacts = new Map<string, JsonRecord>();
  const desired = new Map<string, string>();
  const ask = async (path: string, secret: any, signal: AbortSignal, body?: JsonRecord): Promise<any> => {
    const answer = await secret.use((token: string) => simulated.send({ method: body ? 'POST' : 'GET', url: `https://api.cloudflare.com/client/v4${path}`, token, signal, ...(body ? { body: JSON.stringify(body), headers: { 'content-type': 'application/json' } } : {}) }));
    return { status: answer.status, body: JSON.parse(new TextDecoder().decode(answer.body)) };
  };
  const provider = {
    async observe(call: any, secret: any, { signal }: any): Promise<string> {
      const { status, body } = await ask(paths[`observe:${call.kind}`]!(call), secret, signal);
      if (status !== 200) throw new Error('not readable');
      return digest(body.result.deployments[0].versions);
    },
    async execute(call: any, secret: any, { signal }: any): Promise<any> {
      const change = call.desired_state_digest !== null;
      try {
        const { status, body } = await ask(paths[`${call.operation}:${call.kind}`]!(call), secret, signal, change ? artifacts.get(call.artifact_digest)! : undefined);
        if (status >= 500) return { outcome: change ? 'unknown' : 'unavailable', status, body: null, next: null, cost_microusd: 0 };
        if (status >= 400) return { outcome: 'refused', status, body: null, next: null, cost_microusd: 0 };
        const result = body.result;
        const mapped = call.operation === 'list' ? result.map((r: any) => ({ id: r.id ?? r.queue_id, revision: r.etag }))
          : { ...result, ...(result.bindings ? { bindings: result.bindings.map((b: any) => ({ ...b, ...(b.type === 'queue' ? { queue: fakeId('a:queue') } : {}) })) } : {}) };
        return { outcome: 'ok', status, body: mapped, next: null, cost_microusd: 0 };
      } catch (error) {
        if (error instanceof NoResponse) return { outcome: 'unknown', status: null, body: null, next: null, cost_microusd: 0 };
        throw error;
      }
    },
  };
  const plans = new Map<string, any>();
  const references = new References(randomBytes(32));
  const verifier = { verify: async () => ({ status: 'active', expires_at: null }) };
  const credentials = new Credentials(vault, verifier, { lowestUsable: (h: string) => ledger.lowestUsable(h) }, clock);
  const gate = new Gate({ ledger, references, credentials, cursors: new Cursors(randomBytes(32)), provider, plans: { get: async (d: string) => plans.get(d) ?? null }, clock });
  const context = gate.session({ kind: 'agent', id: 'demo-gefi-agent' }, 'task-one', 'session-one');
  const refs = (p: any): Record<string, string> => Object.fromEntries(references.all(parseProfile(p)).map((t: any) => [t.type === 'scope' ? t.alias : t.resource.alias, t.ref]));

  const last = (): any => ledger.journal.events('demo-gefi').at(-1) ?? ledger.journal.events('_host').at(-1);
  const envelope = (call: CallContext, tool: string, input: any, outcome: JsonRecord, cost = 0): JsonRecord => {
    const event = last();
    return {
      contract: 'cf.reference.result.v1', tool, requestId: input?.requestId ?? null, ...outcome, observedAt: new Date(simulated.now()).toISOString(), sourceRevision: null, coverage: { complete: outcome['status'] === 'ok', gaps: [] },
      evidence: event?.response_digest ? [`ev_${event.response_digest.slice(0, 40)}`] : [], policyRevision: call.policyRevision, auditId: `au_${digest(event).slice(0, 40)}`, cost: { calls: cost, units: cost },
    };
  };
  const failure = (code: string, message: string): JsonRecord => ({ status: 'error', error: { code, message, retryable: code === 'unavailable' || code === 'rate_limited' } });
  const KIND: Record<string, string> = { worker: 'worker', queue: 'queue', d1: 'd1' };
  const host: Host = {
    grant: () => ({ principal: 'demo-gefi-agent', policyRevision: `epoch-${ledger.status().epoch}`, tools: new Set(['cf_list', 'cf_inspect', 'cf_deploy']) }),
    log() {},
    refuse(call, tool, input, code, detail) { ledger.refuse('demo-gefi-agent', 'request_malformed'); return envelope(call, tool, input, failure(code, detail)); },
    async invoke(call, tool, input: any) {
      const target = tool === 'cf_list' ? { operation: 'list', kind: KIND[input.kind] ?? 'unknown', ref: refs(profile)['acct-a'], limit: input.page.limit, cursor: null }
        : tool === 'cf_inspect' ? { operation: 'inspect', kind: 'worker', ref: input.ref.replace(/^ref_/, 'ref_'), limit: 1, cursor: null }
          : { operation: 'deploy', kind: 'worker', ref: refs(profile)['worker-a'], plan_digest: input.planDigest, approval_id: input.approvalRef.replace(/^ap_/, 'approval-'), idempotency_key: digest(input.idempotencyKey).slice(0, 32) };
      const before = simulated.calls.length;
      const result = await gate.invoke(context, JSON.stringify({ contract: 'gefi.cloudflare.request.v1', request_id: input.requestId, profile: input.profile, environment: input.env, deadline_ms: input.deadlineMs, ...target }));
      const cost = simulated.calls.length - before;
      if (result.status !== 'ok') return envelope(call, tool, input, failure(result.status === 'unknown_effect' ? 'unknown_effect' : (CODE[result.reason] ?? 'denied'), result.reason), cost);
      const data = tool === 'cf_list' ? { resources: result.data.map((r: any) => ({ ref: r.ref, kind: input.kind, label: 'unlabelled', revision: r.revision ?? null })), nextCursor: null }
        : tool === 'cf_inspect' ? { kind: 'worker', view: input.view, fields: { compatibility_date: result.data.compatibility_date }, items: result.data.bindings.map(({ name, type }: any) => ({ name, type })), edges: [], gaps: [], nextCursor: null }
          : { jobRef: `jb_${result.attempt}`, targetVersion: desired.get(input.planDigest)! };
      return envelope(call, tool, input, { status: 'ok', data }, cost);
    },
  };

  const sent: any[] = [];
  const server = new McpServer(CATALOGUE, host, (message) => sent.push(message));
  await server.receive({ jsonrpc: '2.0', id: 0, method: 'initialize', params: { protocolVersion: '2025-11-25' } });
  await server.receive({ jsonrpc: '2.0', method: 'notifications/initialized' });
  let id = 0;
  const call = async (name: string, input: JsonRecord): Promise<any> => {
    await server.receive({ jsonrpc: '2.0', id: (id += 1), method: 'tools/call', params: { name, arguments: common(input) } });
    return sent.find((m) => m.id === id).result.structuredContent;
  };
  /** Host side: a plan for the version, with a reviewer's signature unless `approved` is false. */
  const release = (version: string, approved = true): JsonRecord => {
    const versions = [{ version_id: version, percentage: 100 }];
    const artifact = { strategy: 'percentage', versions };
    artifacts.set(digest(artifact), artifact);
    const running = simulated.world.collections.get('deployments')!.filter((r) => r.account === ACCOUNT.a).at(-1)!.body['versions'];
    const target = profile.resources[0];
    const iso = (s: number): string => new Date(s * 1000).toISOString().replace('.000Z', 'Z');
    const plan = {
      contract: 'gefi.cloudflare.plan.v1', project: 'demo-gefi', environment: 'dev', profile_digest: digest(profile), operation: 'deploy', kind: 'worker', ref: refs(profile)['worker-a'],
      resource_key: resourceKey(profile, target), base_state_digest: digest(running), desired_state_digest: digest(versions), artifact_digest: digest(artifact), max_cost_microusd: 0, created_at: iso(clock()), expires_at: iso(clock() + 600),
    };
    const planDigest = digest(plan);
    plans.set(planDigest, plan);
    desired.set(planDigest, version);
    const name = `a${planDigest.slice(0, 12)}`;
    if (approved) ledger.recordApproval(world.sign('reviewer', {
      contract: 'gefi.cloudflare.approval.v1', approval_id: `approval-${name}`, nonce: randomBytes(16).toString('hex'), principal: { kind: 'agent', id: 'demo-gefi-agent' }, task: 'task-one', project: 'demo-gefi', environment: 'dev',
      profile_digest: digest(profile), operation: 'deploy', resource_key: plan.resource_key, expected_state_digest: plan.base_state_digest, plan_digest: planDigest, artifact_digest: plan.artifact_digest,
      max_cost_microusd: 0, policy_epoch: ledger.status().epoch, issued_at: iso(clock()), expires_at: iso(clock() + 300),
    }));
    return { planDigest, approvalRef: `ap_${name}`, idempotencyKey: `release-${planDigest.slice(0, 20)}`, bundleDigest: plan.artifact_digest };
  };
  return { call, release, simulated, ledger, vault, refs, profile, other, REASONS, world, digest };
}

test('B: every reason has a public code, and permission labels are those of issue #60', options, async () => {
  const { REASONS } = await compose({ name: 'healthy', seed: 1 });
  const denied = Object.keys(REASONS).filter((reason) => !(reason in CODE));
  // Everything that is left is a refusal of authority. A new reason has to be placed here on purpose.
  assert.deepEqual(denied, [
    'context_not_host_made', 'signature_invalid', 'signer_role_denied', 'role_separation_violated', 'profile_unknown', 'profile_revoked', 'principal_denied', 'principal_revoked', 'resource_unknown', 'resource_read_only',
    'operation_denied', 'sensitive_view_denied', 'plan_unknown', 'approval_required', 'approval_malformed', 'approval_mismatch', 'approval_expired', 'approval_revoked', 'reviewer_denied', 'release_not_reserved', 'recovery_incomplete', 'credential_mismatch', 'credential_revoked',
    'permission_missing', 'permission_excessive', 'halt_release_invalid', 'attempt_unknown',
  ]);
  const { RULES } = await load('policy/operations.ts');
  assert.deepEqual(unknownPermissions([...RULES.values()].map((r: any) => r.permission)), []);
});

test('B: a read passes the whole path and leaves one finished receipt', options, async () => {
  const { call, simulated, ledger, vault, refs, profile } = await compose({ name: 'healthy', seed: 1 });
  const listed = await call('cf_list', { kind: 'worker', page: { limit: 10 } });
  assert.deepEqual(listed.data.resources.map((r: any) => r.ref), [refs(profile)['worker-a']]);
  const inspected = await call('cf_inspect', { ref: listed.data.resources[0].ref, view: 'bindings' });
  assert.equal(inspected.status, 'ok', JSON.stringify(inspected.error));
  assert.deepEqual(inspected.data.items, [{ name: 'JOBS', type: 'queue' }, { name: 'SIGNING_KEY', type: 'secret_text' }]);
  assert.equal(simulated.calls.length, 2);
  assert.deepEqual(ledger.journal.events('demo-gefi').slice(-3).map((e: any) => [e.event, e.outcome]), [['admitted', 'allowed'], ['dispatched', 'allowed'], ['finished', 'succeeded']]);
  const everything = JSON.stringify([listed, inspected, ledger.journal.events('demo-gefi')]);
  for (const hidden of [CANARY, ACCOUNT.a, ...vault.canaries()]) assert.ok(!everything.includes(hidden));
  ledger.journal.verify('demo-gefi');
});

test('B: a foreign reference, a forged approval and a withdrawn profile reach nobody', options, async () => {
  const { call, release, simulated, ledger, refs, profile, other, world, digest } = await compose({ name: 'healthy', seed: 1 });
  assert.equal((await call('cf_inspect', { ref: refs(other)['worker-a'], view: 'summary' })).error.code, 'denied');
  assert.equal((await call('cf_deploy', release(fakeUuid('a:v2'), false))).error.message, 'approval_required');
  ledger.withdraw(world.sign('operator', { contract: 'gefi.cloudflare.withdrawal.v1', node: 'profile', identity: digest(profile) }));
  assert.equal((await call('cf_list', { kind: 'worker', page: { limit: 10 } })).error.message, 'profile_revoked');
  assert.equal(simulated.calls.length, 0);
});

test('B: an approved release runs once, and drift after the plan stops it', options, async () => {
  const { call, release, simulated } = await compose({ name: 'healthy', seed: 1 });
  const change = release(fakeUuid('a:v2'));
  const drifted = release(fakeUuid('a:v1'));
  assert.equal((await call('cf_deploy', change)).status, 'ok');
  assert.equal((await call('cf_deploy', change)).status, 'ok');
  assert.equal(simulated.effects.length, 1);
  assert.equal((await call('cf_deploy', drifted)).error.code, 'stale');
  assert.equal(simulated.effects.length, 1);
});

test('B: a lost answer is an unknown effect and blocks the resource', options, async () => {
  const { call, release, simulated } = await compose({ name: 'lost', seed: 1, faults: [{ kind: 'lost_acknowledgement', operation: 'release.post.deployments' }] });
  const change = release(fakeUuid('a:v2'));
  assert.equal((await call('cf_deploy', change)).error.code, 'unknown_effect');
  assert.equal((await call('cf_deploy', change)).error.code, 'unknown_effect');
  assert.equal((await call('cf_deploy', release(fakeUuid('a:v1')))).error.message, 'resource_busy');
  assert.equal(simulated.effects.length, 1);
});
