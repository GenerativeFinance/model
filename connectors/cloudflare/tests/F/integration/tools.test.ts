/**
 * Each of the 18 tools through its real handler, as one piece of engineering work, and what clients see of them.
 *
 * The policy, ledger, credentials, handlers and adapters are the real ones. Only the provider is simulated.
 * integration: mock
 */

import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { draftIssue } from '../../../incident/draft.ts';
import { review } from '../../../incident/case.ts';
import { planRemediation } from '../../../incident/remediation.ts';
import { TOOL_NAMES, type ToolName } from '../../../index.ts';
import { connectorCatalogue } from '../../../mcp/connector.ts';
import { plainInput } from '../../../mcp/plain.ts';
import { compile } from '../../../mcp/schema.ts';
import type { JsonRecord } from '../../../mcp/server.ts';
import { digest } from '../../../plans/core.ts';
import { OPERATIONS } from '../../../policy/operations.ts';
import { EPOCH } from '../../../simulator/world.ts';
import { look } from '../../E/evaluate.ts';
import { type CaseSpec, declaredOf, World } from '../../E/world.ts';
import { CHANGE_OPERATIONS, iso, realStack, type Stack, why } from '../harness/stack.ts';

const window = { start: iso(EPOCH / 1000 - 3 * 3600), end: iso(EPOCH / 1000) };
const page = { limit: 10 };
const QUEUE = { name: 'queue-a', retentionSeconds: 691_200, deliveryDelaySeconds: 5 };
const TIMELINE = 'd'.repeat(64);

async function auditor(t: TestContext): Promise<Stack> {
  const checks = new Map<string, object>();
  const s = await realStack({
    checks, who: 'auditor', enabled: [...CHANGE_OPERATIONS, 'workers.scripts.content', 'workers.versions.get'],
    profile: (p) => {
      for (const each of p.principals) if (each.id.endsWith('-auditor')) each.operations = [...OPERATIONS];
      for (const each of p.operations) if (each.operation === 'verify_identity') each.kinds.push('account');
    },
  });
  t.after(s.close);
  checks.set('availability', {
    id: 'availability', ref: s.refs['worker-a'], availability: { targetBps: 9990, unavailableErrorBps: 5000, minimumRequests: 1 }, latency: null, errorBudget: null, dependencies: [],
    freshnessMs: 3_600_000, minimumCoverageBps: 1, queue: null, release: null, bindings: [],
  });
  return s;
}
async function agent(t: TestContext): Promise<Stack> {
  const s = await realStack();
  t.after(s.close);
  return s;
}
function reads(s: Stack): Record<string, object> {
  const ref = s.refs['worker-a'];
  const { snapshotDigest, ruleSetDigest } = s.assessable();
  return {
    cf_capabilities: { accountRef: s.refs['acct-a'], page }, cf_verify_identity: {}, cf_list: { kind: 'worker', page }, cf_search: { kinds: ['worker'], prefix: 'worker', page },
    cf_inspect: { ref, view: 'summary' }, cf_worker_source: { ref, expectedRevision: 'c'.repeat(64) }, cf_metrics: { refs: [ref], metric: 'requests', window, bucketSeconds: 3600, page },
    cf_events: { ref, category: 'deployment', window, page }, cf_health: { ref, window, checkId: 'availability' }, cf_assess: { snapshotDigest, ruleSetDigest, page },
  };
}
/** Session E's real case about its own invented incident, drafted for this project. */
async function incident(s: Stack): Promise<object> {
  const spec: CaseSpec = { id: 't', category: 't', seed: 5, traffic: 9_000, sample: 1, faults: [{ kind: 'release', ref: 'worker-c', ago: 60, share: 3_000 }] };
  const snapshot = await look(new World(spec));
  const file = review(snapshot).cases[0]!;
  const draft = draftIssue(file, file.fingerprint, planRemediation(file, file.fingerprint, snapshot, declaredOf(spec), 'operations'), 'example-owner/example-repo', true);
  s.cases.put('demo-gefi', ['finding-one'], TIMELINE, draft);
  return { mode: 'draft', findingRefs: ['finding-one'], timelineDigest: TIMELINE };
}
const ok = (r: any, what: string): any => { assert.match(why(r), /^(ok|partial)$/, `${what}: ${why(r)}`); return r.data; };

test('an engineer looks, plans, validates, applies, releases, stops, goes back and drafts the incident', async (t) => {
  const answered = new Set<string>();
  const look_ = await auditor(t);
  for (const [name, input] of Object.entries(reads(look_))) { ok(await look_.call(name, input), name); answered.add(name); }
  assert.deepEqual(look_.effects(), []);

  const s = await agent(t);
  const use = async (name: ToolName, input: object): Promise<any> => { const data = ok(await s.call(name, input), `${name} ${s.denied()}`); answered.add(name); return data; };
  // A setting: the host drafts it, the agent plans it by digest, and a person approves the plan outside this session.
  const [line] = s.book.draft(s.request(s.setting('queue-a', QUEUE)), 7200);
  const { planDigest } = await use('cf_plan', line!);
  assert.equal((await use('cf_validate', { planDigest })).valid, true);
  const once = { planDigest, idempotencyKey: 'tools-test-key-0001' };
  assert.equal((await s.call('cf_apply', { ...once, approvalRef: 'approval-none' })).status, 'error');
  assert.deepEqual(s.effects(), []);
  const approvalRef = s.approve({ planDigest } as never);
  const { jobRef } = await use('cf_apply', { ...once, approvalRef });
  assert.equal((await use('cf_job', { jobRef, action: 'status' })).state, 'succeeded');
  assert.equal(s.effects().length, 1);

  // A release that turns out bad: the first step, a stop, and the way back with an approval of its own.
  const old = s.version('worker-a');
  for (const worker of ['worker-a', 'worker-b'] as const) s.book.trust(s.version(worker), { source_sha: 'a'.repeat(40), manifest_digest: digest('older release') });
  const parts: any[] = [];
  for (const each of s.book.draft(s.request(s.releaseOf([10, 100])), 7200, s.extras)) {
    const plan = await use('cf_plan', each);
    const document = s.book.document(plan.planDigest)!;
    parts.push({ planDigest: plan.planDigest, ref: each.ref, bundleDigest: String(document['artifact_digest']) });
  }
  for (const part of parts) part.approvalRef = s.approve(part);
  await s.reserve(parts);
  const [first] = parts;
  const deployed = await use('cf_deploy', { planDigest: first.planDigest, bundleDigest: first.bundleDigest, approvalRef: first.approvalRef, idempotencyKey: 'tools-test-key-0002' });
  assert.deepEqual(s.shares('worker-a'), [10, 90]);
  await use('cf_job', { jobRef: deployed.jobRef, action: 'stop' });
  const [back] = s.publish(s.rollbackOf('worker-a', old), { recovers: s.book.report(first.planDigest)!.job, dataPlan: digest('data plan') });
  await use('cf_rollback', { planDigest: back!.planDigest, versionRef: old, approvalRef: s.approve(back!), idempotencyKey: 'tools-test-key-0003' });
  assert.deepEqual(s.shares('worker-a'), [100]);

  const drafted = await use('cf_incident', await incident(s));
  assert.equal(drafted.issueURL, null);
  assert.match(why(await s.call('cf_incident', { mode: 'draft', findingRefs: ['finding-two'], timelineDigest: TIMELINE })), /^denied/);
  s.ledger.journal.verify('demo-gefi');
  assert.deepEqual(s.ledger.unresolved(), []);

  // A bill covers the whole account, and no source for it is authorized. The tool is hidden, and it says so when called.
  assert.deepEqual(TOOL_NAMES.filter((name) => !answered.has(name)), ['cf_cost']);
  assert.ok(!look_.offered.has('cf_cost'));
});

test('every tool refuses an unknown field and a missing one before any policy or provider', async (t) => {
  const s = await auditor(t);
  const before = s.provider.calls.length;
  for (const name of TOOL_NAMES) {
    for (const input of [{ ...(reads(s)[name] ?? {}), accountId: 'x' }, { requestId: undefined }]) {
      const answer = await s.call(name, input);
      assert.match(why(answer), s.offered.has(name) ? /^invalid\/request_malformed/ : /^denied\/capability_missing/, name);
    }
  }
  assert.equal(s.provider.calls.length, before);
});

test('a cancelled call gets no answer, leaves nothing open and keeps the session usable', async (t) => {
  const s = await auditor(t);
  for (const [name, input] of Object.entries(reads(s))) {
    const id = `cancel-${name}`;
    const running = s.server.receive({ jsonrpc: '2.0', id, method: 'tools/call', params: { name, arguments: { requestId: '00000000-0000-4000-8000-0000000000bb', profile: 'demo-gefi', env: 'dev', version: 1, deadlineMs: 5000, ...input } } });
    await s.server.receive({ jsonrpc: '2.0', method: 'notifications/cancelled', params: { requestId: id } });
    await running;
    assert.equal(s.sent.find((message) => message.id === id), undefined, name);
  }
  assert.deepEqual(s.ledger.unresolved(), []);
  ok(await s.call('cf_list', { kind: 'worker', page }), 'afterwards');
});

/**
 * Rules of the APIs behind the clients. The first two are reported for the API that Claude Code uses, see
 * https://github.com/anthropics/claude-code/issues/4886. A plain object also fits every other function-calling API.
 */
test('the list has only plain input schemas, and each allows whatever the exact schema allows', async (t) => {
  const s = await agent(t);
  const { tools } = await s.ask('tools/list', {});
  assert.ok(tools.length >= 13);
  for (const tool of tools) {
    assert.equal(tool.inputSchema.type, 'object', tool.name);
    for (const rule of ['oneOf', 'anyOf', 'allOf', 'not', 'enum']) assert.ok(!(rule in tool.inputSchema), `${tool.name} ${rule}`);
    assert.match(`mcp__cloudflare-connector__${tool.name}`, /^[A-Za-z0-9_-]{1,64}$/);
    assert.ok(tool.description.length <= 1024, `${tool.name} ${tool.description.length}`);
  }
  const common = { requestId: '00000000-0000-4000-8000-0000000000cc', profile: 'demo-gefi', env: 'dev', version: 1, deadlineMs: 5000 };
  const forms: Record<string, readonly JsonRecord[]> = {
    cf_inspect: [{ ref: 'worker-one', view: 'summary' }, { ref: 'worker-one', view: 'versions', page }],
    cf_plan: [{ action: 'create', parentRef: 'acct-one', desiredDigest: TIMELINE, baseDigest: TIMELINE }, { action: 'deploy', ref: 'worker-one', desiredDigest: TIMELINE, baseDigest: TIMELINE }],
    cf_incident: [{ mode: 'draft', findingRefs: ['finding-one'], timelineDigest: TIMELINE }, { mode: 'submit', findingRefs: ['finding-one'], timelineDigest: TIMELINE, approvalRef: 'approval-one' }],
  };
  for (const { name, inputSchema } of connectorCatalogue()) {
    const { schema, note } = plainInput(inputSchema);
    assert.equal(note !== '', name in forms, name);
    for (const form of forms[name] ?? []) for (const check of [inputSchema, schema]) assert.deepEqual(compile(check)({ ...common, ...form }), [], `${name} ${JSON.stringify(form)}`);
  }
  // The plain schema lets a mixed form through. The server does not.
  const mixed = { ref: s.refs['worker-a'], view: 'versions' };
  assert.deepEqual(compile(tools.find((x: any) => x.name === 'cf_inspect').inputSchema)({ ...common, ...mixed }), []);
  assert.match(why(await s.call('cf_inspect', mixed)), /^invalid/);
  assert.throws(() => plainInput({ type: 'object', anyOf: [] }), /no_plain_form/);
});
