import { badgeFor } from './order-badge.ts';
import type { OrderRecord } from './order-badge.ts';

interface Env {
  orders: {
    openForDispatch(limit: number): Promise<OrderRecord[]>;
    claimDispatch(orderId: string, at: string): Promise<boolean>;
  };
  warehouse: { createParcel(orderId: string, merchantId: string): Promise<void> };
  metrics: { count(name: string, tags: Record<string, string>): void };
}

function readyToShip(order: OrderRecord): boolean {
  return order.dispatchedAt === null && order.settledMinor >= order.totalMinor;
}

export async function runDispatch(env: Env, now: Date): Promise<number> {
  let parcels = 0;
  for (const order of await env.orders.openForDispatch(200)) {
    env.metrics.count('dispatch.seen', { badge: badgeFor(order).text });
    if (!readyToShip(order)) continue;
    if (!(await env.orders.claimDispatch(order.id, now.toISOString()))) continue;
    await env.warehouse.createParcel(order.id, order.merchantId);
    parcels += 1;
  }
  return parcels;
}

export default {
  async scheduled(event: { scheduledTime: number }, env: Env): Promise<void> {
    const parcels = await runDispatch(env, new Date(event.scheduledTime));
    env.metrics.count('dispatch.run', { parcels: String(parcels) });
  },
};
