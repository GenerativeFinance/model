import type { Context } from '../_lib/hono.ts';

export interface WorkspaceContext {
  workspaceId: string;
  accountId: string;
  locale: string;
}

interface LoginRow {
  account_id: string;
  workspace_id: string;
  expires_at: number;
}

function readCookie(header: string | undefined, name: string): string | null {
  for (const part of (header ?? '').split(';')) {
    const [key, ...value] = part.trim().split('=');
    if (key === name) return value.join('=');
  }
  return null;
}

export async function withWorkspace(c: Context, next: () => Promise<void>) {
  const sid = readCookie(c.req.header('cookie'), 'sid');
  if (!sid) return c.json({ error: 'login_required' }, 401);

  const login: LoginRow | null = await c.env.DB.prepare(
    'SELECT account_id, workspace_id, expires_at FROM logins WHERE sid = ?',
  )
    .bind(sid)
    .first();
  if (!login || login.expires_at <= Date.now()) return c.json({ error: 'login_required' }, 401);

  const context: WorkspaceContext = {
    workspaceId: c.req.header('x-workspace-id') ?? login.workspace_id,
    accountId: login.account_id,
    locale: c.req.header('accept-language')?.split(',')[0] ?? 'en',
  };
  c.set('ws', context);
  await next();
}
