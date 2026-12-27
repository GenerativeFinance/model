import { routes } from './route-table.ts';
import type { Actor } from './route-table.ts';

interface Env {
  DB: D1Database;
}

async function loadActor(request: Request, db: D1Database): Promise<Actor | null> {
  const token = request.headers.get('authorization')?.slice('Bearer '.length);
  if (!token) return null;
  const row = await db
    .prepare(
      `SELECT m.user_id, m.seller_id, m.permissions
         FROM access_tokens t JOIN seller_members m ON m.user_id = t.user_id AND m.seller_id = t.seller_id
        WHERE t.token = ? AND t.revoked = 0`,
    )
    .bind(token)
    .first<{ user_id: string; seller_id: string; permissions: string }>();
  return row && { userId: row.user_id, sellerId: row.seller_id, permissions: row.permissions.split(' ') };
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const { pathname } = new URL(request.url);
    const route = routes.find((r) => r.method === request.method && r.path === pathname);
    if (!route) return Response.json({ error: 'no_route' }, { status: 404 });

    const actor = await loadActor(request, env.DB);
    if (!actor) return Response.json({ error: 'unauthenticated' }, { status: 401 });
    if (route.permission && !actor.permissions.includes(route.permission)) {
      return Response.json({ error: 'forbidden', needs: route.permission }, { status: 403 });
    }
    return route.run(actor, request, env.DB);
  },
};
