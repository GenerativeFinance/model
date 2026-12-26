import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { budgets } = await import(`./${process.env.VARIANT}/budget-routes.ts`);

const DB = openD1(`
  CREATE TABLE org_members (user_id TEXT, org_id TEXT, role TEXT, state TEXT);
  CREATE TABLE budgets (id TEXT, org_id TEXT, name TEXT, limit_minor INTEGER, spent_minor INTEGER, currency TEXT);
  INSERT INTO org_members VALUES ('u1','o1','member','active'), ('u1','o2','member','suspended');
  INSERT INTO budgets VALUES ('b1','o1','Travel',1000,400,'USD'), ('b2','o3','Other',1000,0,'USD');
`);
const get = (path, org) =>
  budgets.request(path, { headers: { 'x-org-id': org } }, { DB, authenticate: async () => ({ id: 'u1' }) });

test('a member sees the budgets of the chosen organization', async () => {
  const res = await get('/budgets', 'o1');
  assert.deepEqual((await res.json()).budgets.map((b) => b.id), ['b1']);
  assert.equal((await get('/budgets/b2', 'o1')).status, 404);
});

test('organizations without an active membership are refused', async () => {
  assert.equal((await get('/budgets', 'o2')).status, 403);
  assert.equal((await get('/budgets', 'o3')).status, 403);
});
