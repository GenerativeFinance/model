import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { supportInvoiceLookup } = await import(`./${process.env.VARIANT}/support-lookup.ts`);

const STAFF_DB = openD1(`
  CREATE TABLE staff_grants (staff_id TEXT, name TEXT, revoked_at TEXT);
  CREATE TABLE lookup_log (staff_id TEXT, ticket TEXT, invoice_id TEXT, found INTEGER);
  INSERT INTO staff_grants VALUES ('s1','invoices.lookup',NULL), ('s2','invoices.lookup','2030-01-01');
`);
const MAIN_DB = openD1(`
  CREATE TABLE invoices (id TEXT, organization_id TEXT, status TEXT, total_minor INTEGER, currency TEXT);
  INSERT INTO invoices VALUES ('i1','o1','open',100,'USD');
`);
const lookup = (staffId) =>
  supportInvoiceLookup(new Request('https://staff.example.com/lookup?invoice=i1&ticket=T-1'), {
    STAFF_DB,
    MAIN_DB,
    verifyStaffToken: async () => (staffId ? { staffId } : null),
  });

test('staff with the grant see the invoice and leave a log row', async () => {
  assert.equal((await lookup('s1')).status, 200);
  assert.equal(STAFF_DB.rows('SELECT * FROM lookup_log').length, 1);
});

test('others are refused', async () => {
  assert.equal((await lookup('s2')).status, 403);
  assert.equal((await lookup(null)).status, 401);
});
