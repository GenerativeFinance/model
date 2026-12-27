import { ExpenseRepository } from './expense-repository.ts';
import type { Scope } from './expense-repository.ts';

const CATEGORIES = new Set(['travel', 'software', 'meals', 'office']);
const BOOKKEEPING_ROLES = new Set(['bookkeeper', 'controller']);

interface Env {
  DB: D1Database;
  resolveMember(request: Request): Promise<(Scope & { role: string }) | null>;
}

function reply(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

export async function handleRecode(request: Request, env: Env): Promise<Response> {
  const member = await env.resolveMember(request);
  if (!member) return reply(401, { code: 'sign_in_required' });
  if (!BOOKKEEPING_ROLES.has(member.role)) return reply(403, { code: 'bookkeeping_role_required' });

  const body = (await request.json()) as { expenseIds?: unknown; category?: unknown };
  const ids = Array.isArray(body.expenseIds) ? body.expenseIds.filter((x) => typeof x === 'string') : [];
  if (ids.length === 0 || ids.length > 80) return reply(422, { code: 'expense_ids_invalid' });
  if (typeof body.category !== 'string' || !CATEGORIES.has(body.category)) {
    return reply(422, { code: 'category_unknown' });
  }

  const expenses = new ExpenseRepository(env.DB, { orgId: member.orgId, userId: member.userId });
  const updated = await expenses.recode(ids, body.category);
  return reply(200, { requested: ids.length, updated });
}
