import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1, openKV } from './_lib/d1.mjs';

const { approveBill, deskHeader } = await import(`./${process.env.VARIANT}/bill-approvals.ts`);

function setup() {
  const DB = openD1(`
    CREATE TABLE memberships (org_id TEXT, user_id TEXT, role TEXT, active INTEGER);
    CREATE TABLE bills (id TEXT, org_id TEXT, status TEXT, prepared_by TEXT, approved_by TEXT);
    INSERT INTO memberships VALUES ('o1','u1','approver',1);
    INSERT INTO bills VALUES ('b1','o1','awaiting_approval','u2',NULL);
  `);
  return { DB, CACHE: openKV() };
}
const session = { orgId: 'o1', userId: 'u1' };

test('an approver can approve', async () => {
  assert.equal((await approveBill(setup(), session, 'b1')).status, 200);
});

test('a demotion takes effect on the next approval', async () => {
  const env = setup();
  await deskHeader(env, session);
  await env.DB.prepare("UPDATE memberships SET role = 'preparer'").run();
  const out = await approveBill(env, session, 'b1');
  assert.equal(out.status, 403);
  assert.equal(env.DB.row('SELECT status FROM bills').status, 'awaiting_approval');
});
