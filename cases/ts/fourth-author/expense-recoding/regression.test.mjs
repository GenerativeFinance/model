import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { handleRecode } = await import(`./${process.env.VARIANT}/recode-handler.ts`);

test('recoding changes only expenses of the member organization', async () => {
  const DB = openD1(`
    CREATE TABLE expenses (id TEXT, org_id TEXT, merchant TEXT, amount_minor INTEGER, category TEXT, locked INTEGER, updated_by TEXT);
    INSERT INTO expenses VALUES ('e1','north','Cafe',900,'office',0,NULL), ('e2','south','Rail',4100,'travel',0,NULL);
  `);
  const env = { DB, resolveMember: async () => ({ orgId: 'north', userId: 'u7', role: 'bookkeeper' }) };
  const res = await handleRecode(
    new Request('https://api.example.com/expenses/recode', {
      method: 'POST',
      body: JSON.stringify({ expenseIds: ['e1', 'e2'], category: 'meals' }),
    }),
    env,
  );
  assert.equal(res.status, 200);
  assert.equal(DB.row("SELECT category FROM expenses WHERE id = 'e1'").category, 'meals');
  assert.equal(DB.row("SELECT category FROM expenses WHERE id = 'e2'").category, 'travel');
});
