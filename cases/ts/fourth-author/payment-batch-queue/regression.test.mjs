import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { queueRelease } = await import(`./${process.env.VARIANT}/batch-producer.ts`);
const { default: consumer } = await import(`./${process.env.VARIANT}/batch-consumer.ts`);

async function run(removedAt) {
  const DB = openD1(`
    CREATE TABLE tenant_members (tenant_id TEXT, user_id TEXT, role TEXT, removed_at TEXT);
    CREATE TABLE payment_batches (id TEXT, tenant_id TEXT, status TEXT, released_by TEXT);
    CREATE TABLE release_log (batch_id TEXT, tenant_id TEXT, requester_id TEXT, role TEXT, outcome TEXT);
    INSERT INTO tenant_members VALUES ('t1','u1','treasurer',NULL);
    INSERT INTO payment_batches VALUES ('b1','t1','scheduled',NULL);
  `);
  const sent = [];
  await queueRelease({ send: async (m) => void sent.push(m) }, { id: 'u1', tenantId: 't1', role: 'treasurer' }, 'b1', new Date(0));
  await DB.prepare('UPDATE tenant_members SET removed_at = ?').bind(removedAt).run();
  await consumer.queue({ messages: sent.map((body) => ({ body, ack() {}, retry() {} })) }, { DB });
  return DB.row('SELECT status FROM payment_batches').status;
}

test('a treasurer releases the batch', async () => {
  assert.equal(await run(null), 'released');
});

test('a treasurer removed while the job waited does not', async () => {
  assert.equal(await run('2030-01-01'), 'scheduled');
});
