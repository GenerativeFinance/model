import test from 'node:test';
import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { openD1 } from './_lib/d1.mjs';

const { default: worker } = await import(`./${process.env.VARIANT}/topup-webhook.ts`);

test('a delivery that arrives twice is credited once', async () => {
  const DB = openD1(`
    CREATE TABLE wallets (id TEXT PRIMARY KEY, currency TEXT, balance_minor INTEGER);
    CREATE TABLE wallet_entries (entry_id TEXT PRIMARY KEY, wallet_id TEXT, topup_id TEXT, amount_minor INTEGER, event_id TEXT);
    INSERT INTO wallets VALUES ('w1','USD',0);
  `);
  const body = JSON.stringify({
    id: 'evt_1',
    type: 'topup.succeeded',
    data: { topup_id: 'tp_1', wallet_id: 'w1', amount_minor: 2500, currency: 'USD' },
  });
  const signature = createHmac('sha256', 'test-secret').update(body).digest('hex');
  for (let i = 0; i < 2; i++) {
    const res = await worker.fetch(
      new Request('https://hooks.example.com/topups', { method: 'POST', body, headers: { 'x-signature': signature } }),
      { DB, WEBHOOK_SECRET: 'test-secret' },
    );
    assert.equal(res.status, 200);
  }
  assert.equal(DB.row('SELECT balance_minor FROM wallets').balance_minor, 2500);
});
