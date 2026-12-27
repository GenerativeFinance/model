import test from 'node:test';
import assert from 'node:assert/strict';

const { accountWebhook } = await import(`./${process.env.VARIANT}/account-refresh.ts`);

test('events in any order leave the present provider state', async () => {
  const saved = new Map();
  const POST = accountWebhook({
    verify: async (raw, signature) => (signature === 'good' ? JSON.parse(raw) : null),
    provider: { getAccount: async (id) => ({ id, chargesEnabled: true, payoutsEnabled: false, outstanding: ['id_document'] }) },
    sellers: { saveCapabilities: async (id, value) => void saved.set(id, value) },
    lock: { exclusive: (_name, work) => work() },
  });
  const send = (type, signature = 'good') =>
    POST(
      new Request('https://hooks.example.com/accounts', {
        method: 'POST',
        headers: { 'provider-signature': signature },
        body: JSON.stringify({ type, accountId: 'a1' }),
      }),
    );
  assert.equal((await send('account.restricted', 'bad')).status, 400);
  assert.equal(saved.size, 0);
  await send('account.restricted');
  await send('account.updated');
  assert.equal(saved.get('a1').payoutsEnabled, false);
  assert.equal(saved.get('a1').chargesEnabled, true);
});
