import type { Context } from '../_lib/hono.ts';

export interface OrgContext {
  orgId: string;
  userId: string;
  role: string;
}

export async function orgContext(c: Context, next: () => Promise<void>) {
  const user = await c.env.authenticate(c.req.raw);
  if (!user) return c.json({ error: 'unauthenticated' }, 401);

  const requested = c.req.header('x-org-id');
  if (!requested) return c.json({ error: 'org_header_missing' }, 400);

  const membership = await c.env.DB.prepare(
    `SELECT org_id, role FROM org_members
      WHERE user_id = ? AND org_id = ? AND state = 'active'`,
  )
    .bind(user.id, requested)
    .first();
  if (!membership) return c.json({ error: 'not_a_member' }, 403);

  const org: OrgContext = { orgId: membership.org_id, userId: user.id, role: membership.role };
  c.set('org', org);
  await next();
}
