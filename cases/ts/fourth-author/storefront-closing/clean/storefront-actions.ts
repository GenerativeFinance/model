type Staff = { staff_id: string; storefront_id: string; position: 'owner' | 'staff' };
type Runtime = { db: D1Database; sessionToken: string | null; now: () => number };

let runtime: () => Runtime = () => {
  throw new Error('runtime is not configured');
};

export function configure(next: () => Runtime) {
  runtime = next;
}

async function currentStaff({ db, sessionToken, now }: Runtime): Promise<Staff | null> {
  if (!sessionToken) return null;
  return db
    .prepare(
      `SELECT s.staff_id, s.storefront_id, s.position
         FROM sessions x JOIN staff s ON s.staff_id = x.staff_id
        WHERE x.token = ? AND x.expires_at > ?`,
    )
    .bind(sessionToken, now())
    .first<Staff>();
}

export async function closeStorefront(form: FormData) {
  'use server';
  const rt = runtime();
  const staff = await currentStaff(rt);
  if (!staff || staff.position !== 'owner') return { ok: false, reason: 'not_permitted' };

  const reason = String(form.get('reason') ?? 'unspecified').slice(0, 80);
  const result = await rt.db
    .prepare(
      `UPDATE storefronts SET state = 'closed', closed_by = ?, close_reason = ?, closed_at = ?
        WHERE id = ? AND state = 'open'`,
    )
    .bind(staff.staff_id, reason, rt.now(), staff.storefront_id)
    .run();
  return result.meta.changes === 1 ? { ok: true } : { ok: false, reason: 'already_closed' };
}
