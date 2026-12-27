import test from 'node:test';
import assert from 'node:assert/strict';

const { createExportRoute } = await import(`./${process.env.VARIANT}/export-route.ts`);

async function exportOn(plan, status = 'active') {
  const route = createExportRoute({
    session: async () => ({ orgId: 'o', permissions: ['audit:read'] }),
    subscriptionOf: async () => ({ orgId: 'o', plan, status, periodEnd: new Date('2031-01-01') }),
    async *auditRows() {
      yield { at: '2030-01-01', actor: 'a', action: 'login' };
    },
    now: () => new Date('2030-06-01'),
  });
  return (await route(new Request('https://app.example.com/api/audit/export'))).status;
}

test('the scale plan exports', async () => assert.equal(await exportOn('scale'), 200));
test('the starter plan is asked to upgrade', async () => assert.equal(await exportOn('starter'), 402));
test('a cancelled plan is refused', async () => assert.equal(await exportOn('scale', 'cancelled'), 402));
