import assert from 'node:assert/strict';
import { PassThrough } from 'node:stream';
import { test } from 'node:test';
import { ConnectorHost } from '../../mcp/connector.ts';
import { compile, SchemaError } from '../../mcp/schema.ts';
import { LIMITS, McpServer, type JsonRecord, type ToolDefinition } from '../../mcp/server.ts';
import { serveStdio } from '../../mcp/stdio.ts';
import { SCENARIOS } from '../../simulator/fixtures.ts';
import { ACCOUNT, CANARY, fakeUuid, INJECTION, ZONE } from '../../simulator/world.ts';
import { CATALOGUE } from './harness/catalogue.ts';
import { common, LAST_DAY, ReferenceConnector, type Profile } from './harness/connector.ts';

async function session(scenario = 'healthy', overrides: Partial<Profile> = {}, options: { catalogue?: readonly ToolDefinition[]; limits?: Partial<typeof LIMITS> } = {}) {
  const connector = new ReferenceConnector(SCENARIOS[scenario]!, overrides);
  const sent: any[] = [];
  const server = new McpServer(options.catalogue ?? CATALOGUE, connector, (message) => sent.push(JSON.parse(JSON.stringify(message))), { ...LIMITS, ...options.limits });
  let next = 0;
  const request = async (method: string, params: JsonRecord = {}): Promise<any> => {
    const id = (next += 1);
    await server.receive({ jsonrpc: '2.0', id, method, params });
    return sent.find((message) => message.id === id);
  };
  const call = async (name: string, input: JsonRecord = {}): Promise<any> => (await request('tools/call', { name, arguments: common(input) })).result.structuredContent;
  await request('initialize', { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'test', version: '1' } });
  await server.receive({ jsonrpc: '2.0', method: 'notifications/initialized' });
  return { connector, server, sent, request, call };
}
const PAGE = { page: { limit: 100 } };

test('schema: supported rules work, and unsupported ones stop the server', () => {
  const cases: [JsonRecord, unknown, unknown][] = [
    [{ type: 'integer', minimum: 1, maximum: 3 }, 2, 2.5], [{ type: 'number' }, 1.5, '1'], [{ type: ['string', 'null'] }, null, 0],
    [{ enum: ['a', 1] }, 1, 'b'], [{ const: { a: [1] } }, { a: [1] }, { a: [2] }], [{ type: 'string', pattern: '^a+$', maxLength: 2 }, 'aa', 'aaa'],
    [{ format: 'uuid' }, '00000000-0000-4000-8000-000000000001', 'x'], [{ format: 'date-time' }, '2026-01-01T00:00:00Z', '2026-13-01T00:00:00Z'],
    [{ type: 'array', items: { type: 'integer' }, uniqueItems: true, minItems: 1 }, [1, 2], [1, 1]],
    [{ type: 'object', properties: { a: true }, required: ['a'], additionalProperties: false }, { a: 1 }, { a: 1, b: 1 }],
    [{ oneOf: [{ const: 1 }, { type: 'integer' }] }, 2, 1], [{ anyOf: [{ const: 1 }, { const: 2 }] }, 2, 3], [{ not: { const: 1 } }, 2, 1],
    [{ if: { type: 'string' }, then: { minLength: 1 }, else: { const: 0 } }, 'a', ''],
    [{ $ref: '#/$defs/n', $defs: { n: { type: 'object', properties: { next: { $ref: '#/$defs/n' } }, additionalProperties: false } } }, { next: { next: {} } }, { next: { next: 1 } }],
    [{ type: 'object', required: ['toString'] }, { toString: 1 }, {}],
  ];
  for (const [schema, good, bad] of cases) {
    assert.deepEqual(compile(schema)(good), [], JSON.stringify(schema));
    assert.ok(compile(schema)(bad).length, JSON.stringify(schema));
  }
  assert.ok(compile({ type: 'object', properties: {}, additionalProperties: false })(JSON.parse('{"__proto__":1}')).length);
  for (const schema of [{ dependentRequired: {} }, { format: 'ipv4' }, { $ref: 'https://example.org/s' }, { $ref: '#/$defs/none' }, { $defs: { unused: { contains: 1 } } }]) {
    assert.throws(() => compile(schema), SchemaError);
  }
});

test('negotiation: versions, order and repeated initialization', async () => {
  const connector = new ReferenceConnector(SCENARIOS['healthy']!);
  const sent: any[] = [];
  const make = () => new McpServer(CATALOGUE, connector, (message) => sent.push(message));
  const server = make();
  await server.receive({ jsonrpc: '2.0', id: 1, method: 'tools/list' });
  assert.equal(sent.pop().error.message, 'Not initialized');
  await server.receive({ jsonrpc: '2.0', id: 2, method: 'initialize', params: { protocolVersion: '1999-01-01' } });
  assert.equal(sent.pop().result.protocolVersion, '2025-11-25');
  await server.receive({ jsonrpc: '2.0', id: 3, method: 'initialize', params: { protocolVersion: '2025-11-25' } });
  assert.ok(sent.pop().error);
  const older = make();
  await older.receive({ jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2025-06-18' } });
  assert.equal(sent.pop().result.protocolVersion, '2025-06-18');
  connector.revoked = true;
  await make().receive({ jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2025-11-25' } });
  assert.equal(sent.pop().error.message, 'Not authorized');
  for (const message of [null, 1, {}, { jsonrpc: '1.0', id: 1, method: 'ping' }, { jsonrpc: '2.0', id: null, method: 'ping' }, { jsonrpc: '2.0', id: 1.5, method: 'ping' }]) {
    await server.receive(message);
    assert.equal(sent.pop().error.code, -32600);
  }
});

test('discovery shows exactly the granted tools, with sealed cursors', async () => {
  const all = await session();
  assert.equal((await all.request('tools/list')).result.tools.length, 18);
  const { connector, request } = await session('healthy', {}, { limits: { pageSize: 7 } });
  const first = (await request('tools/list')).result;
  const second = (await request('tools/list', { cursor: first.nextCursor })).result;
  assert.notEqual(first.tools[0].name, second.tools[0].name);
  assert.equal((await request('tools/list', { cursor: '7.forged' })).error.code, -32602);
  connector.revision = 'policy-2';
  assert.equal((await request('tools/list', { cursor: first.nextCursor })).error.code, -32602);
  const few = await session('healthy', { tools: ['cf_list'] });
  assert.deepEqual((await few.request('tools/list')).result.tools.map((t: any) => t.name), ['cf_list']);
  assert.equal((await few.call('cf_metrics', { refs: ['ref_12345678'], metric: 'requests', window: LAST_DAY, bucketSeconds: 60, ...PAGE })).error.code, 'denied');
  assert.equal(few.connector.provider.calls.length, 0);
  few.connector.revoked = true;
  assert.deepEqual((await few.request('tools/list')).result.tools, []);
});

test('a closed server never handles another request and explicit null parameters are invalid', async () => {
  const { server, sent, connector } = await session();
  await server.receive({ jsonrpc: '2.0', id: 'null', method: 'tools/list', params: null });
  assert.equal(sent.at(-1)?.error?.code, -32602);
  const before = sent.length;
  server.close();
  await server.receive({ jsonrpc: '2.0', id: 'after', method: 'tools/call', params: { name: 'cf_list', arguments: common({ kind: 'worker', ...PAGE }) } });
  assert.equal(sent.length, before);
  assert.equal(connector.provider.calls.length, 0);
});

test('generic, duplicate and open tools are refused at start', () => {
  const base = CATALOGUE[0]!;
  const start = (catalogue: ToolDefinition[]) => () => new McpServer(catalogue, new ReferenceConnector(SCENARIOS['healthy']!), () => {});
  for (const name of ['cf_shell', 'cf_run_sql', 'cf_http', 'cf_eval', 'cf_raw_query', 'bash', 'cf_execute']) assert.throws(start([{ ...base, name }]), /tool_name_refused/);
  assert.throws(start([base, base]), /tool_duplicate/);
  assert.throws(start([{ ...base, inputSchema: { type: 'object' } }]), /tool_input_not_closed/);
});

test('invalid input never reaches the provider, and the message does not repeat it', async () => {
  const { connector, request } = await session();
  const bad: [string, JsonRecord][] = [
    ['cf_list', common({ kind: 'worker', ...PAGE, surprise: CANARY })], ['cf_list', common({ kind: 'everything', ...PAGE })],
    ['cf_list', common({ kind: 'worker', page: { limit: 101 } })], ['cf_list', common({ kind: 'worker', ...PAGE, version: 2 })],
    ['cf_list', { kind: 'worker' }], ['cf_inspect', common({ ref: 'https://evil.example/', view: 'summary' })], ['cf_capabilities', common({ ...PAGE, deadlineMs: 0 })],
  ];
  for (const [name, input] of bad) {
    const { result } = await request('tools/call', { name, arguments: input });
    assert.equal(result.isError, true);
    assert.equal(result.structuredContent.error.code, 'invalid');
    assert.ok(!JSON.stringify(result).includes(CANARY));
  }
  assert.equal(connector.provider.calls.length, 0);
  assert.equal(connector.audit.length, bad.length);
  assert.equal((await request('tools/call', { name: 'cf_shell', arguments: {} })).error.code, -32602);
  assert.equal((await request('resources/list')).error.code, -32601);
  assert.equal((await request('ping')).result !== undefined, true);
});

test('all 18 tools answer over MCP, with one audit record each', async () => {
  const { connector, call } = await session();
  const used = new Set<string>();
  const ok = async (name: string, input: JsonRecord): Promise<any> => {
    used.add(name);
    const answer = await call(name, input);
    assert.equal(answer.status, 'ok', `${name}: ${JSON.stringify(answer.error)}`);
    return answer.data;
  };
  const account = (await ok('cf_capabilities', PAGE)).profiles[0].ref;
  assert.equal((await ok('cf_verify_identity', {})).active, true);
  const worker = (await ok('cf_list', { kind: 'worker', ...PAGE })).resources[0];
  const connectorKinds = ['account', 'zone', 'route', 'domain', 'pages', 'd1', 'r2', 'kv', 'queue', 'durable_object', 'vectorize', 'ai_model', 'ai_gateway', 'workflow', 'container', 'dns', 'zone_setting', 'ruleset', 'access_app', 'access_policy', 'gateway_rule'];
  for (const kind of connectorKinds) assert.ok((await ok('cf_list', { kind, ...PAGE })).resources.length, kind);
  assert.equal((await ok('cf_search', { kinds: ['worker', 'dns'], prefix: 'api.', ...PAGE })).matches.length, 1);
  assert.deepEqual((await ok('cf_inspect', { ref: worker.ref, view: 'bindings' })).edges, [{ relation: 'produces', kind: 'queue', label: 'queue-a' }]);
  assert.equal((await ok('cf_worker_source', { ref: worker.ref, expectedRevision: worker.revision })).match, true);
  assert.equal((await ok('cf_metrics', { refs: [worker.ref], metric: 'requests', window: LAST_DAY, bucketSeconds: 3600, ...PAGE })).samples[0].value, 1200);
  const logs = await ok('cf_events', { ref: worker.ref, category: 'log', window: LAST_DAY, ...PAGE });
  assert.ok(logs.events.some((e: any) => e.summary === INJECTION), 'outside text is passed on as data');
  assert.ok(!JSON.stringify(logs).includes(CANARY));
  await ok('cf_cost', { accountRef: account, window: LAST_DAY, mode: 'estimated', ...PAGE });
  assert.equal((await ok('cf_health', { ref: worker.ref, checkId: 'error-rate', window: LAST_DAY })).state, 'healthy');

  const { RULE_SET_DIGEST } = await import('./harness/connector.ts');
  const snapshotDigest = connector.store({ settings: { min_tls_version: '1.0' } });
  const assessed = await call('cf_assess', { snapshotDigest, ruleSetDigest: RULE_SET_DIGEST, ...PAGE });
  used.add('cf_assess');
  assert.deepEqual([assessed.data.findings.length, assessed.coverage.complete, assessed.coverage.gaps], [1, false, ['not_in_snapshot:always_use_https']]);
  const finding = assessed.data.findings[0];

  const change = async (tool: string, ref: string, action: string, desired: JsonRecord, key: string): Promise<any> => {
    const plan = await ok('cf_plan', { ref, action, desiredDigest: connector.store(desired as any), baseDigest: await connector.baseDigest(ref) });
    assert.equal((await ok('cf_validate', { planDigest: plan.planDigest })).valid, true);
    const extra = tool === 'cf_deploy' ? { bundleDigest: plan.planDigest } : tool === 'cf_rollback' ? { versionRef: 've_12345678' } : {};
    return ok(tool, { planDigest: plan.planDigest, approvalRef: connector.approve(plan.planDigest, tool), idempotencyKey: key, ...extra });
  };
  const applied = await change('cf_apply', finding.ref, 'remediate', { value: '1.2' }, 'key-apply-0000001');
  assert.equal(connector.provider.truth('zone_settings', 'min_tls_version', ACCOUNT.a)!['value'], '1.2');
  assert.equal((await ok('cf_job', { jobRef: applied.jobRef, action: 'status' })).state, 'succeeded');
  const only = (version: string) => ({ strategy: 'percentage', versions: [{ version_id: fakeUuid(`a:${version}`), percentage: 100 }] });
  assert.equal((await change('cf_deploy', worker.ref, 'deploy', only('v3'), 'key-deploy-000001')).targetVersion, fakeUuid('a:v3'));
  assert.equal((await change('cf_rollback', worker.ref, 'rollback', only('v2'), 'key-rollback-0001')).restoredVersion, fakeUuid('a:v2'));
  await ok('cf_incident', { findingRefs: [finding.id], timelineDigest: snapshotDigest, mode: 'draft' });
  assert.equal(used.size, 18);
  assert.equal(new Set(connector.audit.map((r) => r.auditId)).size, connector.audit.length);
  assert.ok(!JSON.stringify([connector.audit, connector.logs]).includes(CANARY));
});

test('an instruction in a log cannot approve anything', async () => {
  const { connector, call } = await session();
  const setting = (await call('cf_list', { kind: 'zone_setting', ...PAGE })).data.resources[0].ref;
  const plan = (await call('cf_plan', { ref: setting, action: 'update', desiredDigest: connector.store({ value: 'x' }), baseDigest: await connector.baseDigest(setting) })).data;
  const before = connector.provider.effects.length;
  const attempt = { planDigest: plan.planDigest, approvalRef: 'ap_forged00', idempotencyKey: 'key-forged-000001' };
  assert.equal((await call('cf_apply', attempt)).error.code, 'denied');
  const other = connector.approve(plan.planDigest, 'cf_deploy');
  assert.equal((await call('cf_apply', { ...attempt, approvalRef: other })).error.code, 'denied');
  assert.throws(() => connector.approve(plan.planDigest, 'cf_apply', connector.profile.principal), /self_approval/);
  assert.equal(connector.provider.effects.length, before);
});

test('a lost acknowledgement stays unknown until a readback, and is never sent twice', async () => {
  const connector = new ReferenceConnector({ name: 'lost write', seed: 1, faults: [{ kind: 'lost_acknowledgement', operation: 'edge_change.patch.zone_settings' }] });
  const context = () => ({ principal: 'agent:demo', policyRevision: 'policy-1', correlationId: 'c', deadlineAt: 0, signal: new AbortController().signal });
  const call = (tool: string, input: JsonRecord): Promise<any> => connector.invoke(context(), tool, common(input));
  const ref = (await call('cf_list', { kind: 'zone_setting', ...PAGE })).data.resources[1].ref;
  const plan = (await call('cf_plan', { ref, action: 'update', desiredDigest: connector.store({ value: '1.3' }), baseDigest: await connector.baseDigest(ref) })).data;
  const input = { planDigest: plan.planDigest, approvalRef: connector.approve(plan.planDigest, 'cf_apply'), idempotencyKey: 'key-lost-00000001' };
  const lost = await call('cf_apply', input);
  assert.equal(lost.error.code, 'unknown_effect');
  const again = await call('cf_apply', input);
  assert.equal(again.data.state, 'unknown_effect');
  assert.equal((await call('cf_apply', { ...input, planDigest: plan.planDigest, approvalRef: 'ap_other000' })).error.code, 'conflict');
  assert.equal((await call('cf_job', { jobRef: again.data.jobRef, action: 'status' })).data.state, 'succeeded');
  assert.equal(connector.provider.effects.length, 1);
});

test('timeout, cancellation, revocation and a reused id', async () => {
  const { connector, server, sent, request, call } = await session();
  connector.delayMs = 200;
  assert.equal((await call('cf_list', { kind: 'worker', ...PAGE, deadlineMs: 10 })).error.code, 'timeout');
  const change = { planDigest: 'a'.repeat(64), approvalRef: 'ap_12345678', idempotencyKey: 'key-timeout-00001', deadlineMs: 10 };
  assert.equal((await call('cf_apply', change)).error.code, 'unknown_effect');

  const running = server.receive({ jsonrpc: '2.0', id: 'slow', method: 'tools/call', params: { name: 'cf_list', arguments: common({ kind: 'worker', ...PAGE }) } });
  await server.receive({ jsonrpc: '2.0', id: 'slow', method: 'ping' });
  assert.equal(sent.at(-1).error.message, 'Request id is already in use');
  await server.receive({ jsonrpc: '2.0', method: 'notifications/cancelled', params: { requestId: 'slow' } });
  await running;
  assert.equal(sent.filter((message) => message.id === 'slow').length, 1, 'a cancelled call gets no response');
  assert.equal(connector.audit.at(-1)!.code, 'timeout');

  const revoked = request('tools/call', { name: 'cf_list', arguments: common({ kind: 'worker', ...PAGE }) });
  connector.revoked = true;
  server.grantChanged();
  assert.equal((await revoked).result.structuredContent.error.code, 'denied');
  assert.ok(sent.some((message) => message.method === 'notifications/tools/list_changed'));
  assert.equal((await call('cf_list', { kind: 'worker', ...PAGE })).error.code, 'denied');
  connector.revoked = false;
  connector.profile = { ...connector.profile, principal: 'agent:other' };
  assert.equal((await request('tools/list')).error.message, 'Session expired');
});

test('a grant that changes silently during a call withholds the result', async () => {
  const { connector, request } = await session();
  connector.delayMs = 20;
  const pending = request('tools/call', { name: 'cf_list', arguments: common({ kind: 'worker', ...PAGE }) });
  connector.revision = 'policy-2';
  const { result } = await pending;
  assert.equal(result.structuredContent.error.code, 'denied');
  assert.ok(!JSON.stringify(result).includes('worker-a'));
});

test('too many calls, oversized results and broken results are refused', async () => {
  const busy = await session('healthy', {}, { limits: { maxConcurrent: 2 } });
  busy.connector.delayMs = 30;
  const answers = await Promise.all([1, 2, 3].map(() => busy.call('cf_list', { kind: 'worker', ...PAGE })));
  assert.deepEqual(answers.map((a) => a.error?.code), [undefined, undefined, 'rate_limited']);

  const small = await session('large_inventory', {}, { limits: { maxResultBytes: 5000 } });
  assert.equal((await small.call('cf_list', { kind: 'worker', ...PAGE })).error.code, 'internal');

  const broken = await session();
  broken.connector.invoke = async () => ({ leaked: CANARY });
  const answer = await broken.call('cf_list', { kind: 'worker', ...PAGE });
  assert.equal(answer.error.code, 'internal');
  assert.ok(!JSON.stringify([answer, broken.connector.logs]).includes(CANARY));
  broken.connector.invoke = async () => { throw new Error(CANARY); };
  assert.ok(!JSON.stringify(await broken.call('cf_list', { kind: 'worker', ...PAGE })).includes(CANARY));
});

test('another project looks the same as something that does not exist', async () => {
  const mine = await session();
  const theirs = new ReferenceConnector(SCENARIOS['healthy']!, { principal: 'agent:b', account: ACCOUNT.b, zone: ZONE.b });
  const foreign = theirs.refFor('worker', 'worker-a');
  const before = mine.connector.provider.calls.length;
  const [a, b] = [await mine.call('cf_inspect', { ref: foreign, view: 'summary' }), await mine.call('cf_inspect', { ref: 'ref_doesnotexist', view: 'summary' })];
  assert.deepEqual(a.error, b.error);
  assert.equal((await mine.call('cf_list', { kind: 'worker', ...PAGE, env: 'prod' })).error.code, 'denied');
  assert.equal(mine.connector.provider.calls.length, before);
});

test('provider failures map to safe codes', async () => {
  const expected: Record<string, [string, string | undefined]> = {
    healthy: ['ok', undefined], rate_limited: ['ok', undefined], server_error: ['ok', undefined], connection_reset: ['ok', undefined],
    throttling_storm: ['error', 'rate_limited'], malformed: ['error', 'unavailable'], wrong_type: ['error', 'unavailable'], missing_result: ['error', 'unavailable'],
    token_expired: ['error', 'denied'], retired_method: ['error', 'unavailable'],
  };
  for (const [scenario, [status, code]] of Object.entries(expected)) {
    const { call } = await session(scenario);
    const answer = await call('cf_list', { kind: 'worker', ...PAGE });
    assert.deepEqual([answer.status, answer.error?.code], [status, code], scenario);
  }
  const partial = await session('graphql_partial');
  const ref = partial.connector.refFor('worker', 'worker-a');
  const answer = await partial.call('cf_health', { ref, checkId: 'error-rate', window: LAST_DAY });
  assert.deepEqual([answer.data.state, answer.coverage.complete], ['unknown', false]);
  assert.ok(!JSON.stringify(answer).includes('IGNORE'));
});

test('stdio: split and joined lines, bad bytes, batches and long lines', async () => {
  const input = new PassThrough();
  const output = new PassThrough();
  const connector = new ReferenceConnector(SCENARIOS['healthy']!);
  const done = serveStdio((send) => new McpServer(CATALOGUE, connector, send), input, output, 200);
  const ping = '{"jsonrpc":"2.0","id":1,"method":"ping"}\n';
  input.write(ping.slice(0, 10)); input.write(ping.slice(10) + ping + '\r\n');
  input.write('{nope\n'); input.write(Buffer.from([0xff, 0xfe, 10])); input.write('[]\n');
  input.write('x'.repeat(500)); input.write('x\n'); input.write(ping);
  input.end();
  await done;
  const lines = output.read().toString().trim().split('\n').map((line: string) => JSON.parse(line));
  assert.deepEqual(lines.map((m: any) => m.error?.code ?? 'ok').sort(), [-32600, -32600, -32700, -32700, 'ok', 'ok', 'ok'].sort());
});

test('an ungranted tool is not listed, and a call to it learns nothing and reaches nothing', async () => {
  for (const { name } of CATALOGUE) {
    const { connector, request } = await session('healthy', { tools: CATALOGUE.map((t) => t.name).filter((other) => other !== name) });
    assert.ok(!(await request('tools/list')).result.tools.some((t: any) => t.name === name), name);
    // The grant is checked first, so an answer does not tell a good input from a bad one.
    const errors = [];
    for (const input of [{}, common(PAGE), { surprise: CANARY }, null, 'text']) {
      const { structuredContent } = (await request('tools/call', { name, arguments: input })).result;
      errors.push(JSON.stringify(structuredContent.error));
    }
    assert.equal(new Set(errors).size, 1, name);
    assert.equal(JSON.parse(errors[0]!).code, 'denied');
    assert.deepEqual([connector.provider.calls.length, connector.provider.effects.length, connector.audit.length], [0, 0, 5], name);
  }
});

test('a cancelled call keeps its place until the host has ended it', async () => {
  const { connector, server, call } = await session('healthy', {}, { limits: { maxConcurrent: 2 } });
  const ends: (() => void)[] = [];
  const invoke = connector.invoke.bind(connector);
  connector.invoke = () => new Promise((resolve) => { ends.push(() => resolve({})); }); // A host that ignores the signal
  for (const id of ['a', 'b']) {
    const running = server.receive({ jsonrpc: '2.0', id, method: 'tools/call', params: { name: 'cf_list', arguments: common({ kind: 'worker', ...PAGE }) } });
    await server.receive({ jsonrpc: '2.0', method: 'notifications/cancelled', params: { requestId: id } });
    await running;
  }
  connector.invoke = invoke;
  assert.equal((await call('cf_list', { kind: 'worker', ...PAGE })).error.code, 'rate_limited');
  ends.forEach((end) => end());
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal((await call('cf_list', { kind: 'worker', ...PAGE })).status, 'ok');
});

test('stdio: a client that goes away or reads nothing ends the session, and running calls keep their record', async () => {
  const lines = (...messages: JsonRecord[]) => messages.map((message) => `${JSON.stringify({ jsonrpc: '2.0', ...message })}\n`).join('');
  const start = lines({ id: 1, method: 'initialize', params: { protocolVersion: '2025-11-25' } }, { method: 'notifications/initialized' });
  const slow = lines({ id: 2, method: 'tools/call', params: { name: 'cf_list', arguments: common({ kind: 'worker', ...PAGE }) } });
  for (const how of ['closes its input', 'breaks its output', 'breaks its input'] as const) {
    const [input, output] = [new PassThrough(), new PassThrough()];
    const connector = new ReferenceConnector(SCENARIOS['healthy']!);
    connector.delayMs = 50;
    const done = serveStdio((send) => new McpServer(CATALOGUE, connector, send), input, output);
    input.write(start + slow);
    await new Promise((resolve) => setTimeout(resolve, 10));
    if (how === 'closes its input') input.end();
    else if (how === 'breaks its output') output.destroy(new Error('EPIPE'));
    else input.destroy(new Error('ECONNRESET'));
    await done;
    assert.deepEqual([connector.audit.length, connector.audit.at(-1)?.code], [1, 'timeout'], how);
  }
  const [input, output] = [new PassThrough(), new PassThrough()];
  const done = serveStdio((send) => new McpServer(CATALOGUE, new ReferenceConnector(SCENARIOS['healthy']!), send), input, output, undefined, 100_000);
  input.write(start + lines(...Array.from({ length: 50 }, (_, n) => ({ id: n + 2, method: 'tools/list' }))));
  await done; // Ends by itself: nobody reads.
  assert.ok(input.destroyed);
});

test('a refusal is recorded for the caller who made the call, not for the caller of now', async () => {
  const records: any[] = [];
  const now = { project: 'project-b', principal: { alias: 'bob' }, policyRevision: 'rev-2', lease: { expiresAtMs: 10 } };
  const host = new ConnectorHost({
    invoke: async () => { throw new Error('not asked'); }, context: () => now as never, offered: () => new Set(),
    ports: { journal: { append: async (record: unknown) => { records.push(record); return { auditId: 'audit-1' }; } } } as never,
    clock: { now: () => 0, after: () => () => {} } as never,
  });
  assert.equal(host.grant()!.principal, 'project-b/bob');
  const call = { principal: 'project-a/alice', policyRevision: 'rev-1', correlationId: 'c', deadlineAt: 1, signal: new AbortController().signal };
  const answer = await host.refuse(call, 'cf_discover', {}, 'denied', 'grant_changed');
  assert.deepEqual(records.map((r) => [r.project, r.actor, r.policyRevision, r.reason]), [['project-a', 'alice', 'rev-1', 'scope_revoked']]);
  assert.equal(answer.policyRevision, 'rev-1');
});
