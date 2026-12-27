import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { closeStorefront, configure } = await import(`./${process.env.VARIANT}/storefront-actions.ts`);

async function closeWith(token) {
  const db = openD1(`
    CREATE TABLE sessions (token TEXT, staff_id TEXT, expires_at INTEGER);
    CREATE TABLE staff (staff_id TEXT, storefront_id TEXT, position TEXT);
    CREATE TABLE storefronts (id TEXT, state TEXT, closed_by TEXT, close_reason TEXT, closed_at INTEGER);
    INSERT INTO sessions VALUES ('own','p1',100), ('stf','p2',100);
    INSERT INTO staff VALUES ('p1','sf1','owner'), ('p2','sf1','staff');
    INSERT INTO storefronts VALUES ('sf1','open',NULL,NULL,NULL);
  `);
  configure(() => ({ db, sessionToken: token, now: () => 50 }));
  await closeStorefront(new FormData());
  return db.row('SELECT state FROM storefronts').state;
}

test('staff cannot close the storefront', async () => {
  assert.equal(await closeWith('stf'), 'open');
});

test('the owner can', async () => {
  assert.equal(await closeWith('own'), 'closed');
});
