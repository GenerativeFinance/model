/**
 * Changes from the plan to the verified state, and every way in which they can stop. Real code of all sessions: the
 * tools of Session D run under the policy and the ledger of Session B, through Session A's connector and this session's
 * MCP server, against the simulated provider. No handler and no policy is a stand-in. integration: mock
 */

import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { digest } from '../../../plans/core.ts';
import type { Part } from '../../../release/connector.ts';
import { ACCOUNT } from '../../../simulator/world.ts';
import { type Alias, type Options, realStack, type Stack, why } from '../harness/stack.ts';

const UPLOAD = 'release.post.versions';
const MOVE = 'release.post.deployments';
/** A person looked at what the newer code did to the data. Without this Session D refuses the rollback. */
const DATA_PLAN = digest('data plan');
const OLDER = { source_sha: 'a'.repeat(40), manifest_digest: digest('older release') };

async function stack(t: TestContext, options: Options = {}): Promise<Stack> {
  const s = await realStack(options);
  t.after(s.close);
  return s;
}
/** A release of both Workers that is planned, approved and reserved. */
async function ready(t: TestContext, traffic: readonly number[] = [10, 100], options: Options = {}): Promise<{ s: Stack; a: Part; b: Part; old: string }> {
  const s = await stack(t, options);
  const old = s.version('worker-a');
  for (const worker of ['worker-a', 'worker-b'] as const) s.book.trust(s.version(worker), OLDER);
  const [a, b] = s.publish(s.releaseOf(traffic)) as [Part, Part];
  s.approve(a);
  s.approve(b);
  await s.reserve([a, b]);
  return { s, a, b, old };
}
/** The chain is whole, and nothing in it or in any answer is a token or an account. */
function clean(s: Stack): void {
  s.ledger.journal.verify('demo-gefi');
  const all = JSON.stringify([s.sent, s.events(), s.log]);
  for (const secret of [...s.tokens, ACCOUNT.a, ACCOUNT.b]) assert.ok(!all.includes(secret));
}
const refused = (r: any): void => assert.equal(r.status, 'error', JSON.stringify(r.data));

test('gradual rollout of two Workers in several calls, with a new process before each one', async (t) => {
  const { s, a, b } = await ready(t);
  let attempt = 0;
  for (const [part, worker] of [[a, 'worker-a'], [b, 'worker-b']] as const) {
    s.restart();
    assert.deepEqual((await s.deploy(part, (attempt += 1))).coverage.gaps, ['health_not_checked', 'traffic_steps_left']);
    assert.deepEqual(s.shares(worker), [10, 90]);
    assert.deepEqual(s.steps(part), ['done', 'done', 'pending']);
    const sent = s.effects().length;
    refused(await s.deploy(part, (attempt += 1))); // Nobody looked at its health yet.
    assert.equal(s.effects().length, sent);
    assert.equal(await s.healthy(part), 'match');
    s.restart();
    assert.deepEqual((await s.deploy(part, (attempt += 1))).coverage.gaps, ['health_not_checked']);
    assert.deepEqual(s.shares(worker), [100]);
    assert.equal(await s.healthy(part), 'match');
  }
  assert.deepEqual(s.effects(), [UPLOAD, MOVE, MOVE, UPLOAD, MOVE, MOVE]);
  const job = (await s.job(b)).data;
  assert.equal(job.state, 'succeeded');
  assert.ok(job.steps.every((step: any) => step.state === 'succeeded'));
  assert.equal(s.ledger.releaseStatus(a.planDigest).state, 'done');
  // Each command has one attempt in the ledger, and none is open.
  assert.deepEqual(s.ledger.unresolved(), []);
  clean(s);
});

test('nothing is sent before every part is approved and the release is reserved as a whole', async (t) => {
  const s = await stack(t);
  const [a, b] = s.publish(s.releaseOf([100])) as [Part, Part];
  // A plan may be checked before anybody approved it.
  const checked = await s.call('cf_validate', { planDigest: a.planDigest });
  assert.deepEqual([checked.data?.valid, checked.data?.blockers], [true, []], JSON.stringify(checked));
  assert.equal(why(await s.deploy(a)), 'denied/approval_required');
  s.approve(a);
  // The policy refuses first now: a release needs a reservation, and that needs every approval.
  assert.equal(why(await s.deploy(a, 2)), 'denied/policy_denied');
  s.approve(b);
  refused(await s.deploy(a, 3));
  assert.equal(s.denied(), 'release_not_reserved');
  assert.deepEqual(s.effects(), []);
  await s.reserve([a, b]);
  assert.equal(why(await s.deploy(a, 4)), 'partial');
  clean(s);
});

test('the second Worker waits for the health of the first, and an unhealthy one ends the release', async (t) => {
  const { s, a, b } = await ready(t, [100]);
  refused(await s.deploy(b));
  assert.deepEqual(s.effects(), []);
  assert.equal(why(await s.deploy(a)), 'partial');
  refused(await s.deploy(b, 2));
  assert.equal(await s.book.confirm(a.planDigest, { ok: false }), 'readback_not_ok');
  refused(await s.deploy(b, 3));
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);
  clean(s);
});

test('an approval that runs out between two steps stops the rest, and the traffic stays where it is', async (t) => {
  const { s, a } = await ready(t);
  await s.deploy(a);
  await s.healthy(a);
  s.pass(901);
  s.reconnect();
  assert.match(why(await s.deploy(a, 2)), /^(denied|stale|conflict)\//);
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);
  assert.deepEqual(s.shares('worker-a'), [10, 90]);
  clean(s);
});

test('an approval of somebody without the right, or a withdrawn one, sends nothing', async (t) => {
  const s = await stack(t);
  const [part] = s.publish(s.setting('queue-a', { name: 'queue-a', retentionSeconds: 691_200, deliveryDelaySeconds: 5 })) as [Part];
  assert.throws(() => s.approve(part, 900, 'stranger'));
  refused(await s.apply(part));
  s.approve(part);
  s.withdraw(part);
  refused(await s.apply(part, 2));
  assert.deepEqual(s.effects(), []);
  clean(s);
});

const SETTINGS: readonly (readonly [Alias, Record<string, any>, string])[] = [
  ['queue-a', { name: 'queue-a', retentionSeconds: 691_200, deliveryDelaySeconds: 5 }, 'ok'],
  ['kv-a', { name: 'cache-b' }, 'ok'],
  ['worker-a', { observability: true, logpush: true }, 'ok'],
  ['route-a', { pattern: 'zone-a.example/v2/*', worker: 'worker-a' }, 'ok'],
  // Resolvers may hold the old record for its lifetime. A person has to look again later.
  ['dns-www', { type: 'CNAME', name: 'www.zone-a.example', content: 'worker-a.example', ttl: 120, proxied: true }, 'partial'],
];
test('one setting of each family is changed once, and a repeated call sends nothing', async (t) => {
  const s = await stack(t);
  for (const [index, [alias, desired, wanted]] of SETTINGS.entries()) {
    const [part] = s.publish(s.setting(alias, desired)) as [Part];
    assert.equal((await s.call('cf_validate', { planDigest: part.planDigest })).data?.valid, true, alias);
    s.approve(part);
    const done = await s.apply(part);
    assert.equal(why(done), wanted, `${alias} ${s.denied()}`);
    assert.deepEqual((await s.apply(part)).data, done.data, alias);
    refused(await s.apply(part, 2));
    assert.equal(s.effects().length, index + 1, alias);
  }
  clean(s);
});

test('a setting outside dev runs as well', async (t) => {
  const s = await stack(t, { environment: 'staging' });
  const [part] = s.publish(s.setting('queue-a', { name: 'queue-a', retentionSeconds: 691_200, deliveryDelaySeconds: 5 })) as [Part];
  s.approve(part);
  assert.equal(why(await s.apply(part)), 'ok', s.denied() ?? '');
  assert.equal(s.effects().length, 1);
  clean(s);
});

test('somebody else was faster: another deployment, a newer upload, or another setting', async (t) => {
  await t.test('deployment', async (u) => {
    const { s, a } = await ready(u);
    const theirs = s.versionsOf('worker-a')[0]!;
    s.provider.world.collections.get('deployments')!.push({ id: 'theirs', account: ACCOUNT.a, parent: 'worker-a', body: { id: 'theirs', strategy: 'percentage', created_on: new Date(s.clock.now()).toISOString(), versions: [{ version_id: theirs.id, percentage: 100 }] } });
    refused(await s.deploy(a));
    assert.deepEqual(s.effects(), []);
  });
  await t.test('setting', async (u) => {
    const s = await stack(u);
    const [part] = s.publish(s.setting('queue-a', { name: 'queue-a', retentionSeconds: 691_200, deliveryDelaySeconds: 5 })) as [Part];
    s.approve(part);
    const queue = s.own('queues', s.profile.resources.find((r) => r.alias === 'queue-a')!.id);
    queue.body = { ...queue.body, settings: { delivery_delay: 60, message_retention_period: 345_600 } };
    assert.equal(why(await s.apply(part)), 'stale/source_changed');
    assert.deepEqual(s.effects(), []);
  });
});

test('a deployment without an answer: nothing is sent again, and a later look settles it', async (t) => {
  const { s, a, b } = await ready(t, [100], { faults: [{ kind: 'lost_acknowledgement', operation: MOVE }] });
  const answer = await s.deploy(a);
  t.diagnostic(`${why(answer)} ${s.steps(a).join(' ')}`);
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);
  s.restart();
  refused(await s.deploy(a, 2));
  refused(await s.deploy(b));
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);
  s.pass(66);
  assert.notEqual((await s.look('worker-a')).status, 'error');
  assert.deepEqual(s.steps(a), ['done', 'done']);
  assert.deepEqual(s.ledger.unresolved(), []);
  clean(s);
});

test('an upload without an answer is never sent again, and nothing more of the release runs', async (t) => {
  const { s, a, b } = await ready(t, [100], { faults: [{ kind: 'lost_acknowledgement', operation: UPLOAD }] });
  const lost = await s.deploy(a);
  assert.deepEqual([lost.error.code, lost.error.retryable], ['unknown_effect', false]);
  s.pass(66);
  await s.look('worker-a');
  s.restart();
  for (const [part, attempt] of [[a, 1], [a, 2], [b, 1]] as const) refused(await s.deploy(part, attempt));
  assert.deepEqual(s.effects(), [UPLOAD]);
  const job = (await s.job(a)).data;
  assert.deepEqual([job.steps[0].state, job.unresolved], ['unknown', ['change_0_upload']]);
  // An upload does not change what is served. So a look at the unchanged traffic must not pass for its result.
  assert.deepEqual([s.steps(a)[0], s.ledger.releaseStatus(a.planDigest).state, s.ledger.unresolved().length], ['unknown', 'stopped', 1]);
  // Nobody knows whether that upload exists. So the next release is neither reserved, nor sent, nor called valid.
  const [next, second] = s.publish(s.releaseOf([100])) as [Part, Part];
  s.approve(next);
  s.approve(second);
  await assert.rejects(s.reserve([next, second]), (error: any) => error.code === 'environment_busy');
  refused(await s.deploy(next));
  assert.deepEqual((await s.call('cf_validate', { planDigest: next.planDigest })).data.blockers, ['newest_upload_from_elsewhere']);
  assert.deepEqual(s.effects(), [UPLOAD]);
  clean(s);
});

test('a setting that the provider applied by half is not called done, and nothing else runs until a person looked', async (t) => {
  const s = await stack(t, { faults: [{ kind: 'partial_apply', operation: 'storage_change.patch.queues' }] });
  const [part] = s.publish(s.setting('queue-a', { name: 'queue-a', retentionSeconds: 691_200, deliveryDelaySeconds: 5 })) as [Part];
  s.approve(part);
  const half = await s.apply(part);
  assert.notEqual(why(half), 'ok', JSON.stringify(half));
  assert.deepEqual(s.provider.effects.map((e) => [e.operation, e.complete]), [['storage_change.patch.queues', false]]);
  const job = (await s.job(part)).data;
  assert.ok(['unknown', 'failed', 'stopped'].includes(job.state), job.state);
  const [next] = s.publish(s.setting('queue-a', { name: 'queue-a', retentionSeconds: 1_036_800, deliveryDelaySeconds: 5 })) as [Part];
  s.approve(next);
  refused(await s.apply(next));
  assert.equal(s.effects().length, 1);
  clean(s);
});

test('a halt between two steps stops everything, and its release does not start the work again', async (t) => {
  const { s, a } = await ready(t);
  await s.deploy(a);
  await s.healthy(a);
  s.ledger.engageHalt();
  refused(await s.deploy(a, 2));
  s.release();
  s.activate();
  s.reconnect();
  refused(await s.deploy(a, 3));
  assert.equal((await s.call('cf_list', { kind: 'worker', page: { limit: 10 } })).status, 'ok', 'reading works again');
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);
  clean(s);
});

test('cf_job stops a release between two steps for good, in the ledger and in the job', async (t) => {
  const { s, a, b } = await ready(t);
  await s.deploy(a);
  await s.healthy(a);
  const stopped = await s.job(a, 'stop');
  assert.equal(stopped.data?.state, 'stopped', JSON.stringify(stopped));
  assert.equal(s.ledger.releaseStatus(a.planDigest).state, 'held', 'part of the traffic is on the new version');
  refused(await s.deploy(a, 2));
  refused(await s.deploy(b));
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);
  assert.match(why(await s.call('cf_job', { jobRef: 'ref-unknown', action: 'stop' })), /^denied\//);
  clean(s);
});

test('environment locking: a held release keeps every other one out until a rollback that names it has repaired it', async (t) => {
  const { s, a, old } = await ready(t);
  await s.deploy(a);
  assert.equal(await s.book.confirm(a.planDigest, { ok: false }), 'readback_not_ok');
  await s.job(a, 'stop');
  assert.deepEqual(s.shares('worker-a'), [10, 90]);

  const [stranger] = s.publish(s.rollbackOf('worker-a', old), { dataPlan: DATA_PLAN }) as [Part];
  s.approve(stranger);
  refused(await s.rollback(stranger, old));
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);

  const [repair] = s.publish(s.rollbackOf('worker-a', old), { recovers: s.book.report(a.planDigest)!.job, dataPlan: DATA_PLAN }) as [Part];
  refused(await s.rollback(repair, old)); // The approval of the release does not cover its rollback.
  s.approve(repair);
  const back = await s.rollback(repair, old, 2);
  assert.equal(why(back), 'partial', `${JSON.stringify(back)} ${s.denied()}`);
  assert.deepEqual([back.data.restoredVersion, back.coverage.gaps], [old, ['health_not_checked', 'data_not_restored']]);
  assert.deepEqual(s.shares('worker-a'), [100]);
  assert.equal(s.version('worker-a'), old);
  assert.equal(await s.book.confirm(repair.planDigest, { ok: true, release: OLDER }), 'match');
  assert.equal(s.ledger.releaseStatus(a.planDigest).state, 'recovered');
  assert.equal(s.book.report(repair.planDigest)!.state, 'verified');
  assert.deepEqual(s.effects(), [UPLOAD, MOVE, MOVE]);

  // The environment is free again: another release can be reserved.
  const [next, second] = s.publish(s.releaseOf([100])) as [Part, Part];
  s.approve(next);
  s.approve(second);
  await s.reserve([next, second]);
  // The newest upload was given up by the rollback. Its bindings came from the version in use, so the next one may follow.
  assert.equal((await s.call('cf_validate', { planDigest: next.planDigest })).data.valid, true);
  assert.equal(why(await s.deploy(next)), 'partial', s.denied() ?? '');
  assert.deepEqual(s.effects(), [UPLOAD, MOVE, MOVE, UPLOAD, MOVE]);
  clean(s);
});

test('two releases at once: the second is refused while the first is open', async (t) => {
  const { s, a } = await ready(t);
  await s.deploy(a);
  const [c, d] = s.publish(s.releaseOf([100])) as [Part, Part];
  s.approve(c);
  s.approve(d);
  await assert.rejects(s.reserve([c, d]), (error: any) => /environment_busy|busy/.test(`${error.code} ${error.message}`));
  refused(await s.deploy(c));
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);
});

test('two calls at the same moment do the work of one', async (t) => {
  const { s, a } = await ready(t, [100]);
  const answers = await Promise.all([s.deploy(a, 1), s.deploy(a, 2), s.deploy(a, 3)]);
  assert.equal(answers.filter((r) => r.status !== 'error').length, 1, answers.map(why).join(' '));
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);
  clean(s);
});

test('outside dev each Worker needs a gradual rollout and an approval, and the same chain runs', async (t) => {
  const { s, a } = await ready(t, [10, 100], { environment: 'staging' });
  assert.equal(why(await s.deploy(a)), 'partial', String(s.denied()));
  assert.deepEqual(s.shares('worker-a'), [10, 90]);
  clean(s);
});
