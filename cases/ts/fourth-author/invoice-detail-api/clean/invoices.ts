import { Hono } from '../_lib/hono.ts';

type Session = { userId: string; organizationId: string };
type Env = {
  Bindings: { DB: D1Database; SESSIONS: KVNamespace };
  Variables: { session: Session };
};

export const invoices = new Hono<Env>();

invoices.use('*', async (c, next) => {
  const token = c.req.header('authorization')?.replace(/^Bearer /, '');
  const session = token ? await c.env.SESSIONS.get(`session:${token}`, 'json') : null;
  if (!session) return c.json({ error: 'unauthenticated' }, 401);
  c.set('session', session);
  await next();
});

invoices.get('/invoices', async (c) => {
  const { organizationId } = c.get('session') as Session;
  const { results } = await c.env.DB.prepare(
    'SELECT id, number, status, total_minor, currency FROM invoices WHERE organization_id = ? ORDER BY number DESC LIMIT 50',
  )
    .bind(organizationId)
    .all();
  return c.json({ data: results });
});

invoices.get('/invoices/:id', async (c) => {
  const session = c.get('session') as Session;
  const invoice = await c.env.DB.prepare(
    'SELECT id, number, status, customer_name, total_minor, currency FROM invoices WHERE id = ? AND organization_id = ?',
  )
    .bind(c.req.param('id'), session.organizationId)
    .first();
  if (!invoice) return c.json({ error: 'invoice_not_found' }, 404);

  const { results: lines } = await c.env.DB.prepare(
    'SELECT description, quantity, amount_minor FROM invoice_lines WHERE invoice_id = ? ORDER BY position',
  )
    .bind(invoice.id)
    .all();
  return c.json({ data: { ...invoice, lines, viewedBy: session.userId } });
});
