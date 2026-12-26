import test from 'node:test';
import assert from 'node:assert/strict';

const { saveBillingProfile } = await import(`./${process.env.VARIANT}/save-billing-profile.ts`);

test('the profile is written for the organization of the session', async () => {
  const written = [];
  const deps = {
    auth: async () => ({ userId: 'u1', orgId: 'org_1' }),
    can: async (_user, org) => org === 'org_1',
    profiles: { upsert: async (p) => void written.push(p) },
    revalidate() {},
  };
  const out = await saveBillingProfile(deps, {
    legalName: 'Example Trading',
    invoiceEmail: 'ap@example.com',
    orgId: 'org_2',
  });
  assert.equal(out.status, 'saved');
  assert.equal(written.length, 1);
  assert.equal(written[0].orgId, 'org_1');
});
