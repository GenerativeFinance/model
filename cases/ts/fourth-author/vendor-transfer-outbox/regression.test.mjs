import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { TransferOutbox } = await import(`./${process.env.VARIANT}/transfer-outbox.ts`);

test('a bill is transferred once even when the first answer is lost', async () => {
  const db = openD1(`CREATE TABLE transfers (id TEXT PRIMARY KEY, org_id TEXT, vendor_ref TEXT, amount_minor INTEGER,
    currency TEXT, provider_key TEXT, state TEXT, provider_id TEXT)`);
  const made = new Map();
  let calls = 0;
  const outbox = new TransferOutbox(db, {
    async createTransfer({ idempotencyKey }) {
      if (!made.has(idempotencyKey)) made.set(idempotencyKey, `tr_${made.size + 1}`);
      if (++calls === 1) throw new Error('timeout');
      return { transferId: made.get(idempotencyKey) };
    },
  });
  const bill = { id: 'b1', vendorRef: 'v1', amountMinor: 900, currency: 'USD' };
  await outbox.enqueue('o1', bill);
  await outbox.enqueue('o1', bill);
  assert.deepEqual(await outbox.flush(), { sent: 0, failed: 1 });
  assert.deepEqual(await outbox.flush(), { sent: 1, failed: 0 });
  assert.equal(made.size, 1);
});
