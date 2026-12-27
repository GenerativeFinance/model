import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { default: app } = await import(`./${process.env.VARIANT}/app.ts`);

const DB = openD1(`
  CREATE TABLE member_grants (org_id TEXT, user_id TEXT, grant_name TEXT);
  CREATE TABLE sweep_rules (org_id TEXT PRIMARY KEY, floor_minor INTEGER, enabled INTEGER, changed_by TEXT);
  INSERT INTO member_grants VALUES ('o1','boss','treasury.admin');
`);
const send = (method, userId, body) =>
  app.request(
    '/treasury/sweep-rule',
    { method, body: body && JSON.stringify(body) },
    { DB, session: async () => ({ orgId: 'o1', userId }) },
  );

test('a member without the grant is refused on every method', async () => {
  assert.equal((await send('PUT', 'temp', { floorMinor: 1, enabled: true })).status, 403);
  assert.equal((await send('DELETE', 'temp')).status, 403);
  assert.equal(DB.rows('SELECT * FROM sweep_rules').length, 0);
});

test('a treasury admin can set the rule', async () => {
  assert.equal((await send('PUT', 'boss', { floorMinor: 5000, enabled: true })).status, 200);
  assert.equal(DB.row('SELECT floor_minor FROM sweep_rules').floor_minor, 5000);
});
