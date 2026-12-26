import { Hono } from '../_lib/hono.ts';

type Admin = { userId: string; orgId: string };

export const treasuryHandlers = new Hono<{ Bindings: { DB: D1Database } }>();

treasuryHandlers.put('/sweep-rule', async (c) => {
  const admin: Admin = c.get('admin');
  const { floorMinor, enabled } = await c.req.json();
  if (!Number.isSafeInteger(floorMinor) || floorMinor < 0) return c.json({ error: 'floor_invalid' }, 422);

  await c.env.DB.prepare(
    `INSERT INTO sweep_rules (org_id, floor_minor, enabled, changed_by) VALUES (?1, ?2, ?3, ?4)
     ON CONFLICT (org_id) DO UPDATE SET floor_minor = ?2, enabled = ?3, changed_by = ?4`,
  )
    .bind(admin.orgId, floorMinor, enabled === true ? 1 : 0, admin.userId)
    .run();
  return c.json({ floorMinor, enabled: enabled === true });
});

treasuryHandlers.delete('/sweep-rule', async (c) => {
  const admin: Admin = c.get('admin');
  await c.env.DB.prepare('DELETE FROM sweep_rules WHERE org_id = ?').bind(admin.orgId).run();
  return c.json({ removed: true });
});
