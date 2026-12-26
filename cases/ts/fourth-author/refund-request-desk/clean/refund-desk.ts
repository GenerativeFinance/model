import { ensureNext } from './refund-lifecycle.ts';
import type { Refund, RefundState } from './refund-lifecycle.ts';

export interface Actor {
  id: string;
  orgId: string;
  grants: ReadonlySet<string>;
}

export interface RefundStore {
  find(orgId: string, id: string): Promise<Refund | undefined>;
  replace(next: Refund, expectedVersion: number): Promise<boolean>;
}

export class RefundDesk {
  private readonly store: RefundStore;

  constructor(store: RefundStore) {
    this.store = store;
  }

  async approve(actor: Actor, id: string): Promise<Refund> {
    const refund = await this.open(actor, 'refunds:approve', id);
    ensureNext(refund, 'approved');
    return this.write(refund, 'approved', actor);
  }

  async reject(actor: Actor, id: string): Promise<Refund> {
    const refund = await this.open(actor, 'refunds:approve', id);
    ensureNext(refund, 'rejected');
    return this.write(refund, 'rejected', actor);
  }

  async confirmPaid(actor: Actor, id: string): Promise<Refund> {
    const refund = await this.open(actor, 'refunds:settle', id);
    ensureNext(refund, 'paid');
    return this.write(refund, 'paid', actor);
  }

  private async open(actor: Actor, grant: string, id: string): Promise<Refund> {
    if (!actor.grants.has(grant)) throw new Error('grant_missing');
    const refund = await this.store.find(actor.orgId, id);
    if (!refund) throw new Error('refund_unknown');
    return refund;
  }

  private async write(refund: Refund, state: RefundState, actor: Actor): Promise<Refund> {
    const next: Refund = {
      ...refund,
      state,
      version: refund.version + 1,
      history: [...refund.history, { state, by: actor.id }],
    };
    if (!(await this.store.replace(next, refund.version))) throw new Error('refund_changed_meanwhile');
    return next;
  }
}
