import type { ReleaseJob } from './batch-producer.ts';

interface Env {
  DB: D1Database;
}

async function note(db: D1Database, job: ReleaseJob, outcome: string, role: string | null) {
  await db
    .prepare('INSERT INTO release_log (batch_id, tenant_id, requester_id, role, outcome) VALUES (?, ?, ?, ?, ?)')
    .bind(job.batchId, job.tenantId, job.requesterId, role, outcome)
    .run();
}

async function release(db: D1Database, job: ReleaseJob): Promise<void> {
  const membership = await db
    .prepare('SELECT role FROM tenant_members WHERE tenant_id = ? AND user_id = ? AND removed_at IS NULL')
    .bind(job.tenantId, job.requesterId)
    .first<{ role: string }>();
  const role = membership?.role ?? null;
  if (role !== 'treasurer') {
    await note(db, job, 'refused', role);
    return;
  }

  const moved = await db
    .prepare(
      `UPDATE payment_batches SET status = 'released', released_by = ?
        WHERE id = ? AND tenant_id = ? AND status = 'scheduled'`,
    )
    .bind(job.requesterId, job.batchId, job.tenantId)
    .run();
  await note(db, job, moved.meta.changes === 1 ? 'released' : 'skipped', role);
}

export default {
  async queue(batch: MessageBatch<ReleaseJob>, env: Env): Promise<void> {
    for (const message of batch.messages) {
      try {
        await release(env.DB, message.body);
        message.ack();
      } catch (error) {
        console.error('release failed', message.body.batchId, error);
        message.retry({ delaySeconds: 60 });
      }
    }
  },
};
