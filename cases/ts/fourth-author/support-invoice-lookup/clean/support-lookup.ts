interface Env {
  STAFF_DB: D1Database;
  MAIN_DB: D1Database;
  verifyStaffToken(request: Request): Promise<{ staffId: string } | null>;
}

interface InvoiceSummary {
  id: string;
  organization_id: string;
  status: string;
  total_minor: number;
  currency: string;
}

async function hasSupportGrant(db: D1Database, staffId: string): Promise<boolean> {
  const row = await db
    .prepare("SELECT 1 AS ok FROM staff_grants WHERE staff_id = ? AND name = 'invoices.lookup' AND revoked_at IS NULL")
    .bind(staffId)
    .first();
  return row !== null;
}

export async function supportInvoiceLookup(request: Request, env: Env): Promise<Response> {
  const staff = await env.verifyStaffToken(request);
  if (!staff) return Response.json({ error: 'staff_login_required' }, { status: 401 });
  if (!(await hasSupportGrant(env.STAFF_DB, staff.staffId))) {
    return Response.json({ error: 'grant_required' }, { status: 403 });
  }

  const url = new URL(request.url);
  const invoiceId = url.searchParams.get('invoice');
  const ticket = url.searchParams.get('ticket');
  if (!invoiceId || !ticket) return Response.json({ error: 'invoice_and_ticket_required' }, { status: 400 });

  const invoice = await env.MAIN_DB.prepare(
    'SELECT id, organization_id, status, total_minor, currency FROM invoices WHERE id = ?',
  )
    .bind(invoiceId)
    .first<InvoiceSummary>();
  await env.STAFF_DB.prepare('INSERT INTO lookup_log (staff_id, ticket, invoice_id, found) VALUES (?, ?, ?, ?)')
    .bind(staff.staffId, ticket, invoiceId, invoice ? 1 : 0)
    .run();

  return invoice ? Response.json({ invoice }) : Response.json({ error: 'invoice_not_found' }, { status: 404 });
}
