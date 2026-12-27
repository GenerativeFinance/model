interface Env {
  DB: D1Database;
  CACHE: KVNamespace;
}

interface Session {
  orgId: string;
  userId: string;
}

interface Membership {
  role: 'approver' | 'preparer';
  active: number;
}

const CACHE_SECONDS = 3600;

async function memberFromDb(env: Env, { orgId, userId }: Session): Promise<Membership | null> {
  return env.DB.prepare('SELECT role, active FROM memberships WHERE org_id = ? AND user_id = ?')
    .bind(orgId, userId)
    .first<Membership>();
}

async function memberFromCache(env: Env, session: Session): Promise<Membership | null> {
  const key = `membership/${session.orgId}/${session.userId}`;
  const hit = await env.CACHE.get<Membership>(key, 'json');
  if (hit) return hit;
  const fresh = await memberFromDb(env, session);
  if (fresh) await env.CACHE.put(key, JSON.stringify(fresh), { expirationTtl: CACHE_SECONDS });
  return fresh;
}

export async function deskHeader(env: Env, session: Session) {
  const viewer = await memberFromCache(env, session);
  return { showsApprovalTab: viewer?.role === 'approver', orgId: session.orgId };
}

export async function approveBill(env: Env, session: Session, billId: string) {
  const approver = await memberFromCache(env, session);
  if (!approver || approver.active !== 1 || approver.role !== 'approver') {
    return { status: 403, body: { error: 'approver_role_required' } };
  }

  const update = await env.DB.prepare(
    `UPDATE bills SET status = 'approved', approved_by = ?
      WHERE id = ? AND org_id = ? AND status = 'awaiting_approval' AND prepared_by <> ?`,
  )
    .bind(session.userId, billId, session.orgId, session.userId)
    .run();
  if (update.meta.changes === 0) return { status: 409, body: { error: 'bill_not_approvable' } };
  return { status: 200, body: { id: billId, status: 'approved' } };
}
