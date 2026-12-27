export interface Subscription {
  orgId: string;
  plan: 'starter' | 'growth' | 'scale';
  status: 'trialing' | 'active' | 'past_due' | 'cancelled';
  periodEnd: Date;
}

export const PLAN_LIMITS = {
  starter: { seats: 3, auditExport: false },
  growth: { seats: 15, auditExport: false },
  scale: { seats: 100, auditExport: true },
} as const;

function isCurrent(subscription: Subscription, at: Date): boolean {
  const live = subscription.status === 'active' || subscription.status === 'trialing';
  return live && subscription.periodEnd.getTime() > at.getTime();
}

export function canAddSeat(subscription: Subscription | null, usedSeats: number, at: Date): boolean {
  if (!subscription || !isCurrent(subscription, at)) return false;
  return usedSeats < PLAN_LIMITS[subscription.plan].seats;
}

export function canExportAudit(subscription: Subscription | null, at: Date): boolean {
  if (!subscription) return false;
  return isCurrent(subscription, at) && PLAN_LIMITS[subscription.plan].auditExport;
}
