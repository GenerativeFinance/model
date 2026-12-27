import { Hono } from '../_lib/hono.ts';
import type { Context } from '../_lib/hono.ts';
import { treasuryHandlers } from './treasury-handlers.ts';

const app = new Hono<{ Bindings: { DB: D1Database } }>();

function requireGrant(grant: string) {
  return async (c: Context, next: () => Promise<void>) => {
    const session = await c.env.session(c.req.raw);
    if (!session) return c.json({ error: 'unauthenticated' }, 401);
    const row = await c.env.DB.prepare(
      'SELECT 1 AS ok FROM member_grants WHERE org_id = ? AND user_id = ? AND grant_name = ?',
    )
      .bind(session.orgId, session.userId, grant)
      .first();
    if (!row) return c.json({ error: 'forbidden' }, 403);
    c.set('admin', { userId: session.userId, orgId: session.orgId });
    await next();
  };
}

app.get('/health', (c) => c.json({ ok: true }));
app.use('/treasury/*', requireGrant('treasury.admin'));
app.route('/treasury', treasuryHandlers);

export default app;
