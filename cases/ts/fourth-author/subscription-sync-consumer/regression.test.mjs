import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { default: consumer } = await import(`./${process.env.VARIANT}/subscription-sync.ts`);

const event = (type, created, status) => ({
  id: `evt_${created}`,
  type,
  created,
  data: { subscription: { id: 'sub_1', customer: 'cus_1', status, plan: 'team', current_period_end: 5000 } },
});

test('a delayed update does not revive a cancelled subscription', async () => {
  const DB = openD1(
    'CREATE TABLE subscriptions (provider_id TEXT PRIMARY KEY, customer_ref TEXT, status TEXT, plan TEXT, period_end INTEGER, event_created INTEGER)',
  );
  const bodies = [
    event('subscription.created', 100, 'active'),
    event('subscription.deleted', 300, 'active'),
    event('subscription.updated', 200, 'active'),
  ];
  await consumer.queue({ messages: bodies.map((body) => ({ body, ack() {}, retry() {} })) }, { DB });
  assert.equal(DB.row('SELECT status FROM subscriptions').status, 'cancelled');
});
