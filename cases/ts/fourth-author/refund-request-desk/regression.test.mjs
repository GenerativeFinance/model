import test from 'node:test';
import assert from 'node:assert/strict';

const { RefundDesk } = await import(`./${process.env.VARIANT}/refund-desk.ts`);

function setup(state) {
  let row = { id: 'r1', orgId: 'o', amountMinor: 500, state, version: 1, history: [] };
  const store = {
    find: async () => row,
    replace: async (next, version) => (row.version === version ? ((row = next), true) : false),
  };
  return { desk: new RefundDesk(store), current: () => row.state };
}
const actor = { id: 'a', orgId: 'o', grants: new Set(['refunds:approve']) };

test('a requested refund can be approved', async () => {
  const { desk, current } = setup('requested');
  await desk.approve(actor, 'r1');
  assert.equal(current(), 'approved');
});

for (const state of ['paid', 'rejected']) {
  test(`a ${state} refund stays ${state}`, async () => {
    const { desk, current } = setup(state);
    await desk.approve(actor, 'r1').catch(() => {});
    assert.equal(current(), state);
  });
}
