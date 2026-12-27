export type RefundState = 'requested' | 'approved' | 'rejected' | 'paid';

export interface Refund {
  id: string;
  orgId: string;
  amountMinor: number;
  state: RefundState;
  version: number;
  history: { state: RefundState; by: string }[];
}

const NEXT: Record<RefundState, readonly RefundState[]> = {
  requested: ['approved', 'rejected'],
  approved: ['paid', 'rejected'],
  rejected: [],
  paid: [],
};

export class LifecycleError extends Error {
  readonly code = 'refund_state_conflict';
}

export function ensureNext(refund: Refund, target: RefundState): void {
  if (!NEXT[refund.state].includes(target)) {
    throw new LifecycleError(`${refund.id}: ${refund.state} -> ${target}`);
  }
}
