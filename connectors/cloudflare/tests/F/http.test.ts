// The local HTTP handler. Nothing outside the tests binds it to a port. integration: mock
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { connect } from 'node:net';
import { test } from 'node:test';
import { fingerprint, LocalHttp, SCOPE, type HttpParts, type Login } from '../../mcp/http.ts';
import type { JsonRecord } from '../../mcp/server.ts';
import { SCENARIOS } from '../../simulator/fixtures.ts';
import { ACCOUNT, ZONE } from '../../simulator/world.ts';
import { common, ReferenceConnector } from './harness/connector.ts';
import { listen, localHttp, logins, TOKENS } from './harness/loopback.ts';

const RESOURCE = 'http://127.0.0.1:4711/mcp';
const START = { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'test', version: '1' } };
const LIST = { name: 'cf_list', arguments: common({ kind: 'worker', page: { limit: 100 } }) };

function world(more: Partial<HttpParts> = {}) {
  const mine = new ReferenceConnector(SCENARIOS['healthy']!);
  const theirs = new ReferenceConnector(SCENARIOS['healthy']!, { principal: 'agent:b', account: ACCOUNT.b, zone: ZONE.b });
  const known = logins(RESOURCE, { [TOKENS.good]: { principal: mine.profile.principal }, [TOKENS.other]: { principal: 'agent:b' } });
  const lines: unknown[] = [];
  const clock = { now: 1_000_000 };
  const http = localHttp(RESOURCE, [mine, theirs], known, { now: () => clock.now, log: (entry) => lines.push(entry), origins: new Set(['http://127.0.0.1:3000']), ...more });
  const send = (body: unknown, headers: Record<string, string | null> = {}, method = 'POST', url = RESOURCE): Promise<Response> => {
    const all: Record<string, string | null> = {
      host: '127.0.0.1:4711', authorization: `Bearer ${TOKENS.good}`, 'content-type': 'application/json', accept: 'application/json, text/event-stream',
      'mcp-protocol-version': '2025-11-25', ...headers,
    };
    const init: RequestInit = { method, headers: Object.entries(all).filter((x): x is [string, string] => x[1] !== null) };
    if (method === 'POST') init.body = typeof body === 'string' ? body : JSON.stringify(body);
    return http.handle(new Request(url, init));
  };
  let next = 0;
  async function start(token = TOKENS.good) {
    const authorization = `Bearer ${token}`;
    const first = await send({ jsonrpc: '2.0', id: 'start', method: 'initialize', params: START }, { authorization });
    assert.equal(first.status, 200);
    const session = first.headers.get('mcp-session-id')!;
    const headers = { authorization, 'mcp-session-id': session };
    assert.equal((await send({ jsonrpc: '2.0', method: 'notifications/initialized' }, headers)).status, 202);
    const ask = (method: string, params: JsonRecord = {}, id: string | number = (next += 1)) => send({ jsonrpc: '2.0', id, method, params }, headers);
    return { first: await first.json() as any, session, headers, ask };
  }
  return { mine, theirs, known, lines, clock, http, send, start };
}

test('it is off: nothing outside the tests uses it, no file of the connector listens, and it takes loopback only', () => {
  const root = new URL('../../', import.meta.url);
  const files = readdirSync(root, { recursive: true, encoding: 'utf8' }).filter((name) => name.endsWith('.ts') && !/^(node_modules|dist|tests)\//.test(name));
  assert.ok(files.length > 50);
  for (const name of files) {
    const text = readFileSync(new URL(name, root), 'utf8');
    assert.ok(!/from ['"][^'"]*mcp\/http\.ts|from ['"]\.\/http\.ts|new LocalHttp/.test(text), `${name} uses the HTTP handler`);
    assert.ok(!/createServer\s*\(|\.listen\s*\(/.test(text), `${name} opens a port`);
  }
  const parts = { use: 'local_test', resource: RESOURCE, origins: new Set<string>(), verify: () => null, open: () => { throw new Error(); }, now: () => 0, log: () => {} } as const;
  for (const resource of ['http://0.0.0.0:80/mcp', 'http://localhost:4711/mcp', 'https://example.org:443/mcp', 'http://10.0.0.1:4711/mcp', 'http://127.0.0.1/mcp', 'http://a@127.0.0.1:4711/mcp', `${RESOURCE}?a=1`]) {
    assert.throws(() => new LocalHttp({ ...parts, resource }), /http_not_local/, resource);
  }
  assert.throws(() => new LocalHttp({ ...parts, use: 'production' as never }), /http_not_local/);
  for (const origin of ['*', 'null']) assert.throws(() => new LocalHttp({ ...parts, origins: new Set([origin]) }), /http_origin_open/);
});

test('a session lists and calls what the grant allows, and promises no announcements', async () => {
  const { mine, start, lines } = world();
  const { first, ask, headers } = await start();
  assert.deepEqual(first.result.capabilities, { tools: { listChanged: false } });
  const listed = await ask('tools/list');
  assert.deepEqual([listed.headers.get('cache-control'), listed.headers.get('access-control-allow-origin')], ['no-store', null]);
  assert.equal((await listed.json() as any).result.tools.length, 18);
  const { result } = await (await ask('tools/call', LIST)).json() as any;
  assert.equal(result.structuredContent.status, 'ok');
  mine.profile = { ...mine.profile, tools: ['cf_capabilities'] };
  assert.deepEqual((await (await ask('tools/list')).json() as any).result.tools.map((t: any) => t.name), ['cf_capabilities']);
  assert.equal((await (await ask('tools/call', LIST)).json() as any).result.structuredContent.error.code, 'denied');
  const kept = JSON.stringify([lines, mine.logs, mine.audit]);
  for (const secret of [TOKENS.good, headers['mcp-session-id']]) assert.ok(!kept.includes(secret));
});

test('address, origin and login are checked on every request, before anything is opened', async () => {
  const { send, http, known, clock } = world();
  const hello = { jsonrpc: '2.0', id: 1, method: 'initialize', params: START };
  const cases: [string, Record<string, string | null>, number][] = [
    ['another host', { host: 'evil.example' }, 421], ['no host', { host: null }, 421], ['a foreign page', { origin: 'https://evil.example' }, 403],
    ['a hidden page', { origin: 'null' }, 403], ['no token', { authorization: null }, 401], ['another scheme', { authorization: `Basic ${TOKENS.good}` }, 401],
    ['an unknown token', { authorization: 'Bearer nobody-knows-this-token' }, 401], ['another type', { 'content-type': 'text/plain' }, 415],
    ['JSON only', { accept: 'application/json' }, 406], ['a session that nobody has', { 'mcp-session-id': 'x' }, 400],
  ];
  for (const [name, headers, status] of cases) assert.equal((await send(hello, headers)).status, status, name);
  const row = (more: Partial<Login>) => { for (const [key, login] of known) known.set(key, { ...login, ...more }); };
  const before = new Map(known);
  row({ audience: 'http://127.0.0.1:9999/mcp' });
  const foreign = await send(hello);
  assert.deepEqual([foreign.status, await foreign.text()], [401, await (await send(hello, { authorization: 'Bearer nobody-knows-this-token' })).text()]);
  for (const [key, login] of before) known.set(key, login);
  row({ expiresAtMs: clock.now });
  assert.equal((await send(hello)).status, 401);
  row({ expiresAtMs: Infinity, scopes: new Set(['something:else']) });
  const scope = await send(hello);
  assert.deepEqual([scope.status, scope.headers.get('www-authenticate')?.includes(`insufficient_scope", scope="${SCOPE}"`)], [403, true]);
  assert.equal(http.sessions, 0);
  row({ scopes: new Set([SCOPE]) });
  assert.equal((await send(hello, { origin: 'http://127.0.0.1:3000' })).status, 200, 'the page that is on the list');
  assert.equal((await send(null, {}, 'GET')).status, 405);
  assert.equal((await send(null, {}, 'OPTIONS')).status, 405);
  assert.equal((await send(hello, {}, 'POST', `${RESOURCE}?access_token=${TOKENS.good}`)).status, 400);
  assert.equal((await send(hello, {}, 'POST', 'http://127.0.0.1:4711/other')).status, 404);
});

test('a session belongs to one login, and a foreign one looks like none', async () => {
  const { start, send, http, known } = world();
  const mine = await start();
  const ping = { jsonrpc: '2.0', id: 1, method: 'ping' };
  const stolen = await send(ping, { ...mine.headers, authorization: `Bearer ${TOKENS.other}` });
  const made = await send(ping, { 'mcp-session-id': 'made-up' });
  assert.deepEqual([stolen.status, await stolen.text()], [404, await made.text()]);
  assert.equal((await send(ping, { 'mcp-session-id': null })).status, 400);
  assert.equal((await send(ping, { ...mine.headers, 'mcp-protocol-version': null })).status, 400);
  assert.equal((await send(ping, { ...mine.headers, 'mcp-protocol-version': '1999-01-01' })).status, 400);
  assert.equal((await send(ping, { ...mine.headers, 'mcp-protocol-version': '2025-06-18' })).status, 400);
  assert.equal((await send(ping, mine.headers)).status, 200);
  assert.equal((await send(null, { ...mine.headers, authorization: `Bearer ${TOKENS.other}` }, 'DELETE')).status, 404);
  assert.equal((await send(null, mine.headers, 'DELETE')).status, 204);
  assert.equal((await send(ping, mine.headers)).status, 404);
  assert.equal(http.sessions, 0);
  const again = await start();
  known.clear();
  assert.equal((await send(ping, again.headers)).status, 401, 'a withdrawn token ends at once');
});

test('a session uses the negotiated older version and refuses tokens that expire or are withdrawn during upload', async () => {
  const { clock, http, known, mine, send } = world();
  const protocol = '2025-06-18';
  const first = await send({ jsonrpc: '2.0', id: 1, method: 'initialize', params: { ...START, protocolVersion: protocol } });
  assert.equal((await first.json() as any).result.protocolVersion, protocol);
  const headers = { 'mcp-session-id': first.headers.get('mcp-session-id')!, 'mcp-protocol-version': protocol };
  assert.equal((await send({ jsonrpc: '2.0', method: 'notifications/initialized' }, headers)).status, 202);
  assert.equal((await send({ jsonrpc: '2.0', id: 2, method: 'tools/list' }, headers)).status, 200);
  const key = fingerprint(TOKENS.good), login = known.get(key)!;
  for (const stop of [() => { clock.now += 1; }, () => known.delete(key)]) {
    known.set(key, { ...login, expiresAtMs: clock.now + 1 });
    let sendBody!: (body: Uint8Array) => void;
    const body = new ReadableStream<Uint8Array>({ start(controller) { sendBody = (bytes) => { controller.enqueue(bytes); controller.close(); }; } });
    const request = new Request(RESOURCE, { method: 'POST', headers: { ...headers, host: '127.0.0.1:4711',
      authorization: `Bearer ${TOKENS.good}`, 'content-type': 'application/json', accept: 'application/json, text/event-stream' },
      body, duplex: 'half' } as RequestInit);
    const pending = http.handle(request);
    await new Promise<void>((ready) => setImmediate(ready));
    stop();
    sendBody(new TextEncoder().encode(JSON.stringify({ jsonrpc: '2.0', id: 3, method: 'tools/call', params: LIST })));
    assert.equal((await pending).status, 401);
  }
  assert.equal(mine.provider.calls.length, 0);
});

test('sessions end when nobody uses them, and there are only so many', async () => {
  const { start, send, http, clock } = world({ limits: { maxSessionsEach: 2, maxSessions: 3 } });
  const first = await start();
  await start();
  const hello = { jsonrpc: '2.0', id: 1, method: 'initialize', params: START };
  assert.equal((await send(hello)).status, 429);
  await start(TOKENS.other);
  clock.now += 10 * 60_000;
  assert.equal((await first.ask('ping')).status, 200);
  clock.now += 10 * 60_000;
  assert.equal((await first.ask('ping')).status, 200, 'used in between');
  assert.equal(http.sessions, 1);
  const refused = await send({ ...hello, params: {} });
  assert.deepEqual([(await refused.json() as any).error.code, refused.headers.get('mcp-session-id'), http.sessions], [-32602, null, 1], 'a failed start leaves nothing');
});

test('revocation during a call withholds its result and ends the session', async () => {
  const { mine, start, http } = world();
  mine.delayMs = 40;
  const one = await start();
  const pending = one.ask('tools/call', LIST);
  await new Promise((resolve) => setTimeout(resolve, 10));
  http.revoke(mine.profile.principal);
  const answer = await pending;
  assert.equal(answer.status, 404);
  assert.ok(!(await answer.text()).includes('worker-a'));
  assert.equal((await one.ask('ping')).status, 404);
});

test('a cancelled call ends without a message, and a used request ID is refused', async () => {
  const { mine, start, send } = world();
  mine.delayMs = 100;
  const { ask, headers } = await start();
  const pending = ask('tools/call', LIST, 'slow');
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal((await ask('ping', {}, 'slow')).status, 400);
  assert.equal((await send({ jsonrpc: '2.0', method: 'notifications/cancelled', params: { requestId: 'slow' } }, headers)).status, 202);
  const ended = await pending;
  assert.deepEqual([ended.status, ended.headers.get('content-type'), await ended.text()], [200, 'text/event-stream', '']);
  assert.equal(mine.audit.at(-1)!.code, 'timeout');
});

test('a lost connection does not cancel a change, and a repeat does not make it twice', async () => {
  const { mine, start } = world();
  const { ask } = await start();
  const ref = mine.refFor('zone_setting', 'min_tls_version');
  const body = async (answer: Promise<Response>) => (await (await answer).json() as any).result.structuredContent;
  const plan = (await body(ask('tools/call', { name: 'cf_plan', arguments: common({ ref, action: 'update', desiredDigest: mine.store({ value: '1.2' }), baseDigest: await mine.baseDigest(ref) }) }))).data;
  const change = { name: 'cf_apply', arguments: common({ planDigest: plan.planDigest, approvalRef: mine.approve(plan.planDigest, 'cf_apply'), idempotencyKey: 'key-http-00000001' }) };
  void ask('tools/call', change); // Nobody reads this answer.
  const again = await body(ask('tools/call', change));
  assert.equal((await body(ask('tools/call', { name: 'cf_job', arguments: common({ jobRef: again.data.jobRef, action: 'status' }) }))).data.state, 'succeeded');
  assert.equal(mine.provider.effects.length, 1);
});

test('large, slow, broken and joined bodies are refused', async () => {
  const { send, http } = world({ limits: { maxBodyBytes: 2_000, bodyMs: 30 } });
  for (const [body, status] of [['x'.repeat(3_000), 413], ['{nope', 400], ['[]', 400], ['{"jsonrpc":"1.0"}', 400], ['{"jsonrpc":"2.0","id":1.5,"method":"ping"}', 400]] as const) {
    assert.equal((await send(body)).status, status, body.slice(0, 20));
  }
  let ended = false;
  const slow = new ReadableStream({ start(it) { it.enqueue(new TextEncoder().encode('{')); }, cancel() { ended = true; } });
  const headers = { host: '127.0.0.1:4711', authorization: `Bearer ${TOKENS.good}`, 'content-type': 'application/json', accept: 'application/json, text/event-stream' };
  assert.equal((await http.handle(new Request(RESOURCE, { method: 'POST', headers, body: slow, duplex: 'half' } as RequestInit))).status, 408);
  assert.ok(ended);
  const crowded = world({ limits: { maxRequests: 1 } });
  crowded.mine.delayMs = 30;
  const { ask } = await crowded.start();
  const statuses = (await Promise.all([ask('tools/call', LIST), ask('ping')])).map((answer) => answer.status);
  assert.deepEqual(statuses, [200, 503]);
});

test('over a real socket on 127.0.0.1 the common transcript gives the same answers', async () => {
  const connector = new ReferenceConnector(SCENARIOS['healthy']!);
  const open = await listen((resource) => localHttp(resource, [connector], logins(resource, { [TOKENS.good]: { principal: connector.profile.principal } })));
  try {
    const { steps } = JSON.parse(readFileSync(new URL('../../clients/transcript.json', import.meta.url), 'utf8'));
    const headers: Record<string, string> = { authorization: `Bearer ${TOKENS.good}`, 'content-type': 'application/json', accept: 'application/json, text/event-stream' };
    const post = (body: unknown) => fetch(open.resource, { method: 'POST', headers, body: JSON.stringify(body) });
    const first = await post({ jsonrpc: '2.0', id: 0, method: 'initialize', params: START });
    Object.assign(headers, { 'mcp-session-id': first.headers.get('mcp-session-id')!, 'mcp-protocol-version': '2025-11-25' });
    await post({ jsonrpc: '2.0', method: 'notifications/initialized' });
    for (const [n, step] of steps.slice(0, 3).entries()) {
      const { result } = await (await post({ jsonrpc: '2.0', id: n + 1, method: 'tools/call', params: { name: step.tool, arguments: common(step.arguments) } })).json() as any;
      assert.deepEqual({ status: result.structuredContent.status, code: result.structuredContent.error?.code ?? null }, step.expect);
    }
    // A browser that was led here by a name of somebody else sends that name.
    const { port } = new URL(open.resource);
    const raw = await new Promise<string>((resolve) => {
      let text = '';
      const socket = connect(Number(port), '127.0.0.1', () => socket.write(`POST /mcp HTTP/1.1\r\nHost: evil.example:${port}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n`));
      socket.on('data', (part) => { text += part; }).on('close', () => resolve(text));
    });
    assert.match(raw, /^HTTP\/1\.1 421 /);
  } finally { await open.close(); }
});
