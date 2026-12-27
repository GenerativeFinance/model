import { Hono } from '../_lib/hono.ts';

type Buyer = { buyerId: string; companyId: string };

const REASONS = ['changed_mind', 'duplicate', 'too_slow'] as const;

export const orders = new Hono<{ Bindings: { DB: D1Database; identify(request: Request): Promise<Buyer | null> } }>();

orders.use('/orders/*', async (c, next) => {
  const buyer = await c.env.identify(c.req.raw);
  if (!buyer) return c.json({ error: 'unauthenticated' }, 401);
  c.set('buyer', buyer);
  await next();
});

orders.get('/orders/:orderId', async (c) => {
  const buyer: Buyer = c.get('buyer');
  const order = await c.env.DB.prepare(
    'SELECT id, status, total_minor FROM orders WHERE id = ? AND company_id = ? AND buyer_id = ?',
  )
    .bind(c.req.param('orderId'), buyer.companyId, buyer.buyerId)
    .first();
  return order ? c.json(order) : c.json({ error: 'order_not_found' }, 404);
});

orders.post('/orders/:orderId/cancel', async (c) => {
  const buyer: Buyer = c.get('buyer');
  const { reason } = await c.req.json();
  if (!REASONS.includes(reason)) return c.json({ error: 'reason_unknown' }, 422);

  const result = await c.env.DB.prepare(
    `UPDATE orders SET status = 'cancelled', cancelled_at = ?, cancel_reason = ?
      WHERE id = ? AND company_id = ? AND buyer_id = ? AND status IN ('placed', 'confirmed')`,
  )
    .bind(new Date().toISOString(), reason, c.req.param('orderId'), buyer.companyId, buyer.buyerId)
    .run();
  if (result.meta.changes === 0) return c.json({ error: 'order_not_cancellable' }, 409);

  return c.json({ id: c.req.param('orderId'), status: 'cancelled' });
});
