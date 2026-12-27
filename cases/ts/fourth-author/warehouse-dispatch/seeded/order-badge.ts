export interface OrderRecord {
  id: string;
  merchantId: string;
  method: 'card' | 'bank_transfer';
  totalMinor: number;
  settledMinor: number;
  buyerConfirmedTransferAt: string | null;
  dispatchedAt: string | null;
}

export interface Badge {
  text: string;
  tone: 'positive' | 'neutral' | 'warning';
}

export function badgeFor(order: OrderRecord): Badge {
  if (order.dispatchedAt) return { text: 'On its way', tone: 'positive' };
  if (order.settledMinor >= order.totalMinor) return { text: 'Paid', tone: 'positive' };
  if (order.method === 'bank_transfer' && order.buyerConfirmedTransferAt) {
    return { text: 'Payment sent', tone: 'positive' };
  }
  if (order.settledMinor > 0) return { text: 'Part paid', tone: 'warning' };
  return { text: 'Awaiting payment', tone: 'neutral' };
}

export function badgeClass(badge: Badge): string {
  return `badge badge--${badge.tone}`;
}
