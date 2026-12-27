import test from 'node:test';
import assert from 'node:assert/strict';

const { createTeamActions } = await import(`./${process.env.VARIANT}/team-actions.ts`);

function setup(permissions) {
  const roles = new Map([['m1', 'viewer']]);
  const store = {
    permissionsOf: async () => permissions,
    addInvite: async () => 'i1',
    updateRole: async (_team, id, role) => void roles.set(id, role),
    deleteMember: async (_team, id) => void roles.delete(id),
  };
  return { roles, actions: createTeamActions(store, async () => ({ id: 'm1', teamId: 't1' })) };
}

test('a member without members:manage cannot change a role', async () => {
  const { roles, actions } = setup(['reports:read']);
  await actions.changeMemberRole({ memberId: 'm1', role: 'admin' }).catch(() => {});
  assert.equal(roles.get('m1'), 'viewer');
});

test('a manager can change a role', async () => {
  const { roles, actions } = setup(['members:manage']);
  await actions.changeMemberRole({ memberId: 'm1', role: 'accountant' });
  assert.equal(roles.get('m1'), 'accountant');
});
