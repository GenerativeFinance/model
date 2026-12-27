import { Hono } from '../_lib/hono.ts';
import { orgContext } from './org-context.ts';
import type { OrgContext } from './org-context.ts';

export const budgets = new Hono<{ Bindings: { DB: D1Database } }>();

budgets.use('*', orgContext);

budgets.get('/budgets', async (c) => {
  const { orgId } = c.get('org') as OrgContext;
  const { results } = await c.env.DB.prepare(
    'SELECT id, name, limit_minor, spent_minor, currency FROM budgets WHERE org_id = ? ORDER BY name',
  )
    .bind(orgId)
    .all();
  return c.json({
    budgets: results.map((b: any) => ({ ...b, remaining_minor: Math.max(b.limit_minor - b.spent_minor, 0) })),
  });
});

budgets.get('/budgets/:id', async (c) => {
  const { orgId } = c.get('org') as OrgContext;
  const budget = await c.env.DB.prepare(
    'SELECT id, name, limit_minor, spent_minor, currency FROM budgets WHERE org_id = ? AND id = ?',
  )
    .bind(orgId, c.req.param('id'))
    .first();
  return budget ? c.json({ budget }) : c.json({ error: 'budget_not_found' }, 404);
});
