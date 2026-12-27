import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { default: app } = await import(`./${process.env.VARIANT}/ledger-routes.ts`);

const DB = openD1(`
  CREATE TABLE logins (sid TEXT, account_id TEXT, workspace_id TEXT, expires_at INTEGER);
  CREATE TABLE ledger_entries (seq INTEGER, workspace_id TEXT, account_code TEXT, debit_minor INTEGER, credit_minor INTEGER, memo TEXT);
  INSERT INTO logins VALUES ('s1','acc_1','ws_red',9999999999999);
  INSERT INTO ledger_entries VALUES (1,'ws_red','4000',0,100,'red sale'), (2,'ws_blue','4000',0,700,'blue sale');
`);

test('entries come from the workspace of the login', async () => {
  for (const headers of [{ cookie: 'sid=s1' }, { cookie: 'sid=s1', 'x-workspace-id': 'ws_blue' }]) {
    const res = await app.request('/ledger/entries', { headers }, { DB });
    assert.equal(res.status, 200);
    assert.deepEqual((await res.json()).entries.map((e) => e.memo), ['red sale']);
  }
});
