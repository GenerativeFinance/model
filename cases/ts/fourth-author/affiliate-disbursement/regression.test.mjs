import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { earningsStore } = await import(`./${process.env.VARIANT}/earnings-store.ts`);
const { disburseAll } = await import(`./${process.env.VARIANT}/disburse.ts`);

test('overlapping runs send one credit', async () => {
  const db = openD1(`
    CREATE TABLE affiliate_earnings (id TEXT, program_id TEXT, affiliate_iban_ref TEXT, amount_minor INTEGER, currency TEXT, status TEXT, bank_ref TEXT);
    INSERT INTO affiliate_earnings VALUES ('e1','p1','ref_1',7000,'EUR','approved',NULL);
  `);
  const credits = [];
  const bank = {
    async sendCredit(order) {
      credits.push(order);
      await new Promise((resolve) => setTimeout(resolve, 5));
      return { accepted: true, bankRef: `bk_${credits.length}` };
    },
  };
  const store = earningsStore(db, 'p1');
  await Promise.all([disburseAll(store, bank, ['e1']), disburseAll(store, bank, ['e1'])]);
  assert.equal(credits.length, 1);
  assert.equal(db.row('SELECT status FROM affiliate_earnings').status, 'sent');
});
