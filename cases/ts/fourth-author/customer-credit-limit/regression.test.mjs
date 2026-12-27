import test from 'node:test';
import assert from 'node:assert/strict';

const { makePatch } = await import(`./${process.env.VARIANT}/credit-limit-route.ts`);

async function patchAs(role) {
  const calls = [];
  const repo = { exists: async () => true, setCreditLimit: async (...args) => void calls.push(args) };
  const PATCH = makePatch(async () => ({ userId: 'u', orgId: 'o', role }), repo);
  const res = await PATCH(
    new Request('https://app.example.com/api', { method: 'PATCH', body: JSON.stringify({ limitMinor: 900000 }) }),
    { params: { customerId: 'c1' } },
  );
  return { status: res.status, calls };
}

test('a clerk is refused', async () => {
  const { status, calls } = await patchAs('clerk');
  assert.equal(calls.length, 0);
  assert.equal(status, 403);
});

test('a controller may set the limit', async () => {
  assert.deepEqual((await patchAs('controller')).calls, [['o', 'c1', 900000]]);
});
