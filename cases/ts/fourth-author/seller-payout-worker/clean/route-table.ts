export interface Actor {
  userId: string;
  sellerId: string;
  permissions: string[];
}

export interface Route {
  method: string;
  path: string;
  permission?: string;
  run(actor: Actor, request: Request, db: D1Database): Promise<Response>;
}

async function whoAmI(actor: Actor) {
  return Response.json({ userId: actor.userId, sellerId: actor.sellerId });
}

async function listPayouts(actor: Actor, _request: Request, db: D1Database) {
  const { results } = await db
    .prepare('SELECT id, amount_minor, currency, status FROM payouts WHERE seller_id = ? ORDER BY id DESC LIMIT 25')
    .bind(actor.sellerId)
    .all();
  return Response.json({ payouts: results });
}

async function setSchedule(actor: Actor, request: Request, db: D1Database) {
  const { interval } = (await request.json()) as { interval?: string };
  if (interval !== 'daily' && interval !== 'weekly') return Response.json({ error: 'interval' }, { status: 422 });
  await db.prepare('UPDATE sellers SET payout_interval = ? WHERE id = ?').bind(interval, actor.sellerId).run();
  return Response.json({ interval });
}

async function replaceSettlementAccount(actor: Actor, request: Request, db: D1Database) {
  const { bankToken } = (await request.json()) as { bankToken?: string };
  if (!bankToken?.startsWith('btok_')) return Response.json({ error: 'bank_token' }, { status: 422 });
  await db
    .prepare('UPDATE sellers SET bank_token = ?, bank_changed_by = ? WHERE id = ?')
    .bind(bankToken, actor.userId, actor.sellerId)
    .run();
  return new Response(null, { status: 204 });
}

export const routes: Route[] = [
  { method: 'GET', path: '/v1/me', run: whoAmI },
  { method: 'GET', path: '/v1/payouts', permission: 'payouts:read', run: listPayouts },
  { method: 'PUT', path: '/v1/payout-schedule', permission: 'payouts:write', run: setSchedule },
  { method: 'PUT', path: '/v1/settlement-account', permission: 'payouts:write', run: replaceSettlementAccount },
];
