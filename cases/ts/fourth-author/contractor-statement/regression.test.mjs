import test from 'node:test';
import assert from 'node:assert/strict';

const { getStatements } = await import(`./${process.env.VARIANT}/statement-api.ts`);
const { fetchNetPayments } = await import(`./${process.env.VARIANT}/statement-client.ts`);

test('the net payment is gross less tax', async () => {
  const source = {
    load: async () => [
      { contractorId: 'k1', period: '2030-05', gross_minor: 100000, withheld_minor: 20000, currency: 'EUR' },
    ],
  };
  const call = async (path) =>
    getStatements(source, { orgId: 'o' }, new URL(path, 'https://api.example.com').searchParams.get('period'));
  assert.deepEqual(await fetchNetPayments(call, '2030-05'), [
    { contractorId: 'k1', amountMinor: 80000, currency: 'EUR' },
  ]);
});
