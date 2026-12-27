export type Role = 'viewer' | 'accountant' | 'admin';

export interface TeamStore {
  permissionsOf(teamId: string, userId: string): Promise<string[]>;
  addInvite(teamId: string, email: string, role: Role): Promise<string>;
  updateRole(teamId: string, memberId: string, role: Role): Promise<void>;
  deleteMember(teamId: string, memberId: string): Promise<void>;
}

interface Me {
  id: string;
  teamId: string;
}

const ROLES: readonly Role[] = ['viewer', 'accountant', 'admin'];

export class ActionError extends Error {
  code: string;
  constructor(code: string) {
    super(code);
    this.code = code;
  }
}

export function createTeamActions(store: TeamStore, currentUser: () => Promise<Me | null>) {
  async function signedIn(): Promise<Me> {
    const me = await currentUser();
    if (!me) throw new ActionError('signed_out');
    return me;
  }

  async function demand(me: Me, permission: string): Promise<void> {
    const granted = await store.permissionsOf(me.teamId, me.id);
    if (!granted.includes(permission)) throw new ActionError('forbidden');
  }

  return {
    async inviteMember(input: { email: string; role: Role }) {
      const me = await signedIn();
      await demand(me, 'members:manage');
      if (!ROLES.includes(input.role)) throw new ActionError('role_unknown');
      return { inviteId: await store.addInvite(me.teamId, input.email.toLowerCase(), input.role) };
    },

    async changeMemberRole(input: { memberId: string; role: Role }) {
      const me = await signedIn();
      await demand(me, 'members:manage');
      if (!ROLES.includes(input.role)) throw new ActionError('role_unknown');
      await store.updateRole(me.teamId, input.memberId, input.role);
      return { memberId: input.memberId, role: input.role };
    },

    async removeMember(input: { memberId: string }) {
      const me = await signedIn();
      await demand(me, 'members:manage');
      if (input.memberId === me.id) throw new ActionError('cannot_remove_self');
      await store.deleteMember(me.teamId, input.memberId);
      return { memberId: input.memberId };
    },
  };
}
