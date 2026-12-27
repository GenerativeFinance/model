import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { default: worker } = await import(`./${process.env.VARIANT}/worker.ts`);

const DB = openD1(`
  CREATE TABLE access_tokens (token TEXT, user_id TEXT, seller_id TEXT, revoked INTEGER);
  CREATE TABLE seller_members (user_id TEXT, seller_id TEXT, permissions TEXT);
  CREATE TABLE sellers (id TEXT, payout_interval TEXT, bank_token TEXT, bank_changed_by TEXT);
  INSERT INTO access_tokens VALUES ('low','u1','s1',0), ('high','u2','s1',0);
  INSERT INTO seller_members VALUES ('u1','s1','payouts:read'), ('u2','s1','payouts:read payouts:write');
  INSERT INTO sellers VALUES ('s1','weekly','btok_old',NULL);
`);
const put = (token, bankToken) =>
  worker.fetch(
    new Request('https://api.example.com/v1/settlement-account', {
      method: 'PUT',
      headers: { authorization: `Bearer ${token}` },
      body: JSON.stringify({ bankToken }),
    }),
    { DB },
  );

test('read-only member cannot replace the settlement account', async () => {
  const res = await put('low', 'btok_new1');
  assert.equal(res.status, 403);
  assert.equal(DB.row('SELECT bank_token FROM sellers').bank_token, 'btok_old');
});

test('payout manager can replace it', async () => {
  assert.equal((await put('high', 'btok_new2')).status, 204);
});
