import { Hono } from '../_lib/hono.ts';
import { withWorkspace } from './workspace-context.ts';
import type { WorkspaceContext } from './workspace-context.ts';

const app = new Hono<{ Bindings: { DB: D1Database } }>();

app.use('/ledger/*', withWorkspace);

app.get('/ledger/entries', async (c) => {
  const ws = c.get('ws') as WorkspaceContext;
  const before = Number(c.req.query('before') ?? Number.MAX_SAFE_INTEGER);
  if (!Number.isSafeInteger(before)) return c.json({ error: 'bad_cursor' }, 400);

  const page = await c.env.DB.prepare(
    `SELECT seq, account_code, debit_minor, credit_minor, memo
       FROM ledger_entries
      WHERE workspace_id = ? AND seq < ?
      ORDER BY seq DESC LIMIT 100`,
  )
    .bind(ws.workspaceId, before)
    .all();

  const last = page.results.at(-1);
  return c.json({ entries: page.results, before: last ? last.seq : null, locale: ws.locale });
});

export default app;
