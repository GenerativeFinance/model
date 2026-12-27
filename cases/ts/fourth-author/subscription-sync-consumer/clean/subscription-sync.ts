type SubscriptionEvent = {
  id: string;
  type: 'subscription.created' | 'subscription.updated' | 'subscription.deleted';
  created: number;
  data: {
    subscription: { id: string; customer: string; status: string; plan: string; current_period_end: number };
  };
};

type Env = { DB: D1Database };

const HANDLED = new Set(['subscription.created', 'subscription.updated', 'subscription.deleted']);

const UPSERT = `
  INSERT INTO subscriptions (provider_id, customer_ref, status, plan, period_end, event_created)
  VALUES (?1, ?2, ?3, ?4, ?5, ?6)
  ON CONFLICT (provider_id) DO UPDATE SET
    status = excluded.status,
    plan = excluded.plan,
    period_end = excluded.period_end,
    event_created = excluded.event_created
  WHERE excluded.event_created > subscriptions.event_created
`;

export async function applySubscriptionEvent(db: D1Database, event: SubscriptionEvent): Promise<boolean> {
  const { subscription } = event.data;
  const status = event.type === 'subscription.deleted' ? 'cancelled' : subscription.status;
  const outcome = await db
    .prepare(UPSERT)
    .bind(
      subscription.id,
      subscription.customer,
      status,
      subscription.plan,
      subscription.current_period_end,
      event.created,
    )
    .run();
  return outcome.meta.changes > 0;
}

export default {
  async queue(batch: MessageBatch<SubscriptionEvent>, env: Env) {
    for (const message of batch.messages) {
      if (!HANDLED.has(message.body.type)) {
        message.ack();
        continue;
      }
      try {
        const applied = await applySubscriptionEvent(env.DB, message.body);
        console.log(JSON.stringify({ event: message.body.id, applied }));
        message.ack();
      } catch {
        message.retry();
      }
    }
  },
};
