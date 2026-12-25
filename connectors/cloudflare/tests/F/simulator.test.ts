import assert from 'node:assert/strict';
import { test } from 'node:test';
import { coverage } from '../../simulator/coverage.ts';
import { coverageToken, graphqlRequest, objectsRequest, requestFor, SCENARIOS } from '../../simulator/fixtures.ts';
import { blockNetwork, credentialNames } from '../../simulator/offline.ts';
import { isWrite, OPERATIONS } from '../../simulator/operations.ts';
import { NoResponse, SimulatedProvider, UnregisteredOperation, type ProviderResponse } from '../../simulator/provider.ts';
import { Recorder, replay } from '../../simulator/transcript.ts';
import { ACCOUNT, CANARY, EPOCH, fakeId, fakeUuid, ZONE } from '../../simulator/world.ts';

const make = (name: string): { provider: SimulatedProvider; token: string } => {
  const provider = new SimulatedProvider(SCENARIOS[name]!);
  return { provider, token: coverageToken(provider) };
};
const parse = (response: ProviderResponse): any => JSON.parse(new TextDecoder().decode(response.body));
const operation = (id: string) => OPERATIONS.find((o) => o.id === id)!;
const ALL = OPERATIONS.map((o) => o.id);

test('all 85 mappings answer, refuse a foreign account and fail unusably', async () => {
  assert.equal(OPERATIONS.length, 85);
  assert.equal(new Set(ALL).size, 85);
  const runs: { provider: SimulatedProvider; unusable: boolean }[] = [];
  for (const row of OPERATIONS) {
    // The two D1 query rows share a path, so the token must hold only the matching role.
    const only = (provider: SimulatedProvider): string => provider.issueToken('one', {
      permissions: [row.permission ?? `unconfirmed:${row.id}`], accounts: [ACCOUNT.a], zones: [ZONE.a], kind: row.collection === 'user' ? 'user' : 'account',
    });
    const good = new SimulatedProvider(SCENARIOS['healthy']!);
    const response = await good.send(requestFor(row, only(good)));
    assert.equal(response.status, 200, `${row.id}: ${new TextDecoder().decode(response.body)}`);
    assert.equal(good.calls[0]!.operation, row.id);
    assert.equal(good.effects.length, isWrite(row) ? 1 : 0, row.id);
    const denied = new SimulatedProvider(SCENARIOS['healthy']!);
    const foreign = row.path.includes('{') ? await denied.send(requestFor(row, only(denied), true)) : await denied.send(requestFor(row, 'sim-token-unknown'));
    assert.ok([401, 403].includes(foreign.status), row.id);
    assert.equal(denied.effects.length, 0);
    const broken = new SimulatedProvider(SCENARIOS['malformed']!);
    const garbled = await broken.send(requestFor(row, only(broken)));
    if (row.behaviour !== 'source') assert.throws(() => parse(garbled));
    runs.push({ provider: good, unusable: false }, { provider: denied, unusable: false }, { provider: broken, unusable: true });
  }
  const report = coverage(runs);
  assert.deepEqual(Object.keys(report.gaps), ['protocol.graphql', 'protocol.s3_list', 'protocol.billable_usage']);
});

test('an unconfirmed permission is not granted by any ordinary role', async () => {
  const provider = new SimulatedProvider(SCENARIOS['healthy']!);
  const token = provider.issueToken('ordinary', { permissions: OPERATIONS.map((o) => o.permission).filter((p) => p !== null), accounts: [ACCOUNT.a], zones: [ZONE.a] });
  for (const row of OPERATIONS.filter((o) => o.permission === null)) assert.equal((await provider.send(requestFor(row, token))).status, 403, row.id);
});

test('unregistered operations are refused and nothing reaches the network', async () => {
  const { provider, token } = make('healthy');
  const guard = blockNetwork();
  try {
    for (const [method, url] of [
      ['GET', 'https://api.cloudflare.com/client/v4/user'],
      ['DELETE', `https://api.cloudflare.com/client/v4/zones/${ZONE.a}`],
      ['GET', 'https://example.org/'],
      ['GET', 'http://api.cloudflare.com/client/v4/accounts'],
      ['GET', 'https://user:pass@api.cloudflare.com/client/v4/accounts'],
      ['GET', 'https://api.cloudflare.com.evil.example/client/v4/accounts'],
      ['PUT', `https://${ACCOUNT.a}.r2.cloudflarestorage.com/bucket-a?list-type=2`],
      ['GET', `https://${ACCOUNT.a}.r2.cloudflarestorage.com/bucket-a/app/one.txt`],
    ] as const) await assert.rejects(provider.send({ method, url, token }), UnregisteredOperation, url);
    const unknown = graphqlRequest(token);
    await assert.rejects(provider.send({ ...unknown, body: JSON.stringify({ query: '{ viewer { zones { id } } }', variables: { account: ACCOUNT.a } }) }), UnregisteredOperation);
    assert.deepEqual(guard.attempts, []);
    await assert.rejects(fetch('https://api.cloudflare.com/'), /network_blocked/);
  } finally { guard.restore(); }
  assert.equal(provider.refusals.length, 9);
});

test('a filter narrows the answer and is never ignored', async () => {
  const provider = new SimulatedProvider(SCENARIOS['healthy']!);
  const token = provider.issueToken('two', { permissions: ['Zone Zone Read', 'Workers R2 Storage Metadata Read'], accounts: [ACCOUNT.a, ACCOUNT.b], zones: [ZONE.a, ZONE.b] });
  const list = async (path: string): Promise<any> => JSON.parse(Buffer.from((await provider.send({ method: 'GET', url: `https://api.cloudflare.com/client/v4${path}`, token })).body).toString('utf8')).result;
  assert.equal((await list('/zones')).length, 2);
  assert.deepEqual((await list(`/zones?account.id=${ACCOUNT.a}`)).map((z: any) => z.id), [ZONE.a]);
  const names = (await list(`/accounts/${ACCOUNT.a}/r2/buckets`)).buckets.map((b: any) => b.name);
  assert.ok(names.length > 0);
  assert.deepEqual((await list(`/accounts/${ACCOUNT.a}/r2/buckets?start_after=${names[0]}`)).buckets.map((b: any) => b.name), names.filter((name: string) => name > names[0]));
});

test('the same seed gives the same transcript, and a changed one is refused', async () => {
  const requests = (token: string) => OPERATIONS.filter((o) => !isWrite(o)).map((o) => requestFor(o, token));
  const first = make('healthy');
  const recorder = new Recorder(first.provider);
  for (const request of requests(first.token)) await recorder.send(request);
  const transcript = recorder.transcript();
  assert.equal(await replay(transcript, new SimulatedProvider(SCENARIOS['healthy']!), requests(first.token)), 'entry_0'); // no token was issued there
  const again = make('healthy');
  assert.equal(await replay(transcript, again.provider, requests(again.token)), null);
  assert.equal(await replay({ ...transcript, seed: 2 }, make('healthy').provider, requests(first.token)), 'transcript_digest');
  assert.ok(!JSON.stringify(transcript).includes('sim-token'));
});

test('pagination: pages, sealed cursors, a loop and S3 continuation', async () => {
  const { provider, token } = make('healthy');
  const keys = requestFor(operation('state.get.kv_keys'), token);
  const page = parse(await provider.send({ ...keys, url: `${keys.url}?limit=2` }));
  assert.equal(page.result.length, 2);
  const cursor: string = page.result_info.cursor;
  const next = parse(await provider.send({ ...keys, url: `${keys.url}?limit=2&cursor=${cursor}` }));
  assert.notDeepEqual(next.result, page.result);
  for (const forged of [`4${cursor.slice(1)}`, 'x', '-1.a']) assert.equal((await provider.send({ ...keys, url: `${keys.url}?limit=2&cursor=${forged}` })).status, 400);
  assert.equal((await provider.send({ ...keys, url: `${keys.url}?limit=0` })).status, 400);
  assert.equal((await provider.send({ ...keys, url: `${keys.url}?surprise=1` })).status, 400);
  const loop = make('cursor_loop');
  const looped = parse(await loop.provider.send({ ...requestFor(operation('state.get.kv_keys'), loop.token) }));
  assert.ok(looped.result_info.cursor.startsWith('0.'));
  const xml = new TextDecoder().decode((await provider.send(objectsRequest(token, '&prefix=app/&max-keys=1'))).body);
  assert.match(xml, /<IsTruncated>true<\/IsTruncated><NextContinuationToken>1</);
  assert.ok(!xml.includes('private/'));
});

test('an ambiguous write really happened, a dropped one did not, and a partial one is half done', async () => {
  const create = operation('storage_change.post.kv');
  for (const [name, applied] of [['lost_acknowledgement', 1], ['connection_reset', 0], ['timeout', 0]] as const) {
    const { provider, token } = make(name);
    await assert.rejects(provider.send(requestFor(create, token)), NoResponse, name);
    assert.equal(provider.effects.length, applied, name);
    // A blind retry shows whether the first attempt landed.
    assert.equal((await provider.send(requestFor(create, token))).status, applied ? 409 : 200, name);
  }
  const { provider, token } = make('partial_apply');
  const patch = { ...requestFor(operation('edge_change.patch.dns'), token), body: JSON.stringify({ content: 'moved.example', ttl: 600 }) };
  assert.equal((await provider.send(patch)).status, 500);
  const record = provider.truth('dns', fakeId('a:dns-old'))!;
  assert.deepEqual([record['content'], record['ttl'], provider.effects[0]!.complete], ['moved.example', 1, false]);
});

test('a stale replica hides a write until the lag has passed', async () => {
  const { provider, token } = make('stale_replica');
  const read = requestFor(operation('edge.get.zone_settings.item'), token);
  await provider.send({ ...requestFor(operation('edge_change.patch.zone_settings'), token), body: '{"value":"1.2"}' });
  assert.equal(parse(await provider.send(read)).result.value, '1.0');
  provider.advance(10_000);
  assert.equal(parse(await provider.send(read)).result.value, '1.2');
});

test('limits, expiry, skew, partial GraphQL and drift', async () => {
  const quota = make('low_quota');
  const list = requestFor(operation('worker.get.scripts'), quota.token);
  const statuses = [];
  for (let n = 0; n < 4; n += 1) statuses.push((await quota.provider.send(list)).status);
  assert.deepEqual(statuses, [200, 200, 200, 429]);
  quota.provider.advance(300_000);
  assert.equal((await quota.provider.send(list)).status, 200);

  const clock = new SimulatedProvider(SCENARIOS['healthy']!);
  const short = clock.issueToken('short', { permissions: ['Workers Metadata Read-Only'], accounts: [ACCOUNT.a], expiresAt: EPOCH + 1000 });
  assert.equal((await clock.send(requestFor(operation('worker.get.scripts'), short))).status, 200);
  clock.advance(1000);
  assert.equal((await clock.send(requestFor(operation('worker.get.scripts'), short))).status, 401);

  const skew = make('clock_skew');
  const date = Date.parse((await skew.provider.send(requestFor(operation('worker.get.scripts'), skew.token))).headers['date']!);
  assert.ok(date - skew.provider.now() > 80_000_000);

  const partial = make('graphql_partial');
  const answer = await partial.provider.send(graphqlRequest(partial.token));
  assert.equal(answer.status, 200);
  assert.ok(parse(answer).data && parse(answer).errors.length === 1);

  const retired = make('retired_method');
  await assert.rejects(retired.provider.send(requestFor(operation('worker.get.scripts'), retired.token)), UnregisteredOperation);
  const argument = make('new_required_argument');
  assert.equal((await argument.provider.send(requestFor(operation('worker.get.versions'), argument.token))).status, 400);
  const role = make('removed_role');
  assert.equal((await role.provider.send(requestFor(operation('edge.get.dns'), role.token))).status, 403);
});

test('releases: a bad split, an unknown version and JSON instead of multipart are refused', async () => {
  const { provider, token } = make('healthy');
  const deploy = requestFor(operation('release.post.deployments'), token);
  for (const versions of [[], [{ version_id: fakeUuid('a:v2'), percentage: 90 }], [{ version_id: fakeUuid('b:v2'), percentage: 100 }]]) {
    assert.equal((await provider.send({ ...deploy, body: JSON.stringify({ versions }) })).status, 400);
  }
  const upload = requestFor(operation('release.post.versions'), token);
  assert.equal((await provider.send({ ...upload, headers: { 'content-type': 'application/json' }, body: '{}' })).status, 400);
  assert.equal(provider.effects.length, 0);
});

test('secret values are never kept, and credential variables are noticed', async () => {
  const { provider, token } = make('healthy');
  const answer = await provider.send({ ...requestFor(operation('release.put.secrets'), token), body: JSON.stringify({ name: 'K', text: CANARY }) });
  assert.ok(!new TextDecoder().decode(answer.body).includes(CANARY));
  assert.ok(!JSON.stringify([provider.effects, provider.calls]).includes(CANARY));
  assert.deepEqual(credentialNames({ PATH: '/bin', CLOUDFLARE_API_TOKEN: 'x', MY_SECRET: 'x' }), ['CLOUDFLARE_API_TOKEN', 'MY_SECRET']);
});
