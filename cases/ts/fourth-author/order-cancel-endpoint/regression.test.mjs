import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { orders } = await import(`./${process.env.VARIANT}/orders-api.ts`);

const DB = openD1(`
  CREATE TABLE orders (id TEXT, company_id TEXT, buyer_id TEXT, status TEXT, total_minor INTEGER, cancelled_at TEXT, cancel_reason TEXT);
  INSERT INTO orders VALUES ('o1','c','b','placed',100,NULL,NULL), ('o2','c','b','shipped',100,NULL,NULL);
`);
const env = { DB, identify: async () => ({ buyerId: 'b', companyId: 'c' }) };
const cancel = (id) =>
  orders.request(`/orders/${id}/cancel`, { method: 'POST', body: JSON.stringify({ reason: 'duplicate' }) }, env);

test('a placed order can be cancelled', async () => {
  assert.equal((await cancel('o1')).status, 200);
});

test('a shipped order keeps its status', async () => {
  assert.equal((await cancel('o2')).status, 409);
  assert.equal(DB.row("SELECT status FROM orders WHERE id = 'o2'").status, 'shipped');
});
