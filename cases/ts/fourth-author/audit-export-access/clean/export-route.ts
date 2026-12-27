import { canExportAudit } from './entitlements.ts';
import type { Subscription } from './entitlements.ts';

interface Services {
  session(request: Request): Promise<{ orgId: string; permissions: string[] } | null>;
  subscriptionOf(orgId: string): Promise<Subscription | null>;
  auditRows(orgId: string, from: string): AsyncIterable<{ at: string; actor: string; action: string }>;
  now(): Date;
}

const cell = (value: string) => `"${value.replaceAll('"', '""').replace(/^([=+\-@])/, "'$1")}"`;

export function createExportRoute(services: Services) {
  return async (request: Request): Promise<Response> => {
    const session = await services.session(request);
    if (!session) return Response.json({ error: 'unauthorized' }, { status: 401 });
    if (!session.permissions.includes('audit:read')) return Response.json({ error: 'forbidden' }, { status: 403 });

    const subscription = await services.subscriptionOf(session.orgId);
    if (!canExportAudit(subscription, services.now())) {
      return Response.json({ error: 'upgrade_required', feature: 'audit_export' }, { status: 402 });
    }

    const from = new URL(request.url).searchParams.get('from') ?? '1970-01-01';
    if (!/^\d{4}-\d{2}-\d{2}$/.test(from)) return Response.json({ error: 'bad_date' }, { status: 400 });
    const lines = ['at,actor,action'];
    for await (const row of services.auditRows(session.orgId, from)) {
      lines.push([row.at, row.actor, row.action].map(cell).join(','));
    }
    return new Response(lines.join('\n'), { headers: { 'content-type': 'text/csv' } });
  };
}
