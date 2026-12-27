import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1, openKV } from './_lib/d1.mjs';

const { invoices } = await import(`./${process.env.VARIANT}/invoices.ts`);

const DB = openD1(`
  CREATE TABLE invoices (id TEXT PRIMARY KEY, organization_id TEXT, number INTEGER, status TEXT, customer_name TEXT, total_minor INTEGER, currency TEXT);
  CREATE TABLE invoice_lines (invoice_id TEXT, position INTEGER, description TEXT, quantity INTEGER, amount_minor INTEGER);
  INSERT INTO invoices VALUES ('inv_a','org_a',1,'open','Alder Ltd',5000,'EUR'), ('inv_b','org_b',2,'open','Birch Ltd',9000,'EUR');
  INSERT INTO invoice_lines VALUES ('inv_a',1,'Hosting',1,5000), ('inv_b',1,'Audit',1,9000);
`);
const SESSIONS = openKV({ 'session:tok': JSON.stringify({ userId: 'u1', organizationId: 'org_a' }) });
const get = (path) => invoices.request(path, { headers: { authorization: 'Bearer tok' } }, { DB, SESSIONS });

test('own invoice is returned with lines', async () => {
  const res = await get('/invoices/inv_a');
  assert.equal(res.status, 200);
  assert.equal((await res.json()).data.lines.length, 1);
});

test('invoice of another organization is not found', async () => {
  assert.equal((await get('/invoices/inv_b')).status, 404);
});
