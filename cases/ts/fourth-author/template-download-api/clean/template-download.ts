interface Env {
  DB: D1Database;
  FILES: { get(key: string): Promise<{ body: BodyInit; size: number } | null> };
  whoIs(request: Request): Promise<{ orgId: string; userId: string } | null>;
  now(): number;
}

const ROUTE = /^\/templates\/([a-z0-9_-]+)\/download$/;

async function licenseFor(env: Env, orgId: string, templateId: string) {
  return env.DB.prepare(
    `SELECT id, version_limit FROM licenses WHERE org_id = ? AND template_id = ?
        AND revoked_at IS NULL AND expires_at > ?`,
  )
    .bind(orgId, templateId, env.now())
    .first<{ id: string; version_limit: number }>();
}

export async function downloadTemplate(request: Request, env: Env): Promise<Response> {
  const [, templateId] = ROUTE.exec(new URL(request.url).pathname) ?? [];
  if (!templateId) return new Response('Not found', { status: 404 });

  const caller = await env.whoIs(request);
  if (!caller) return new Response('Sign in first', { status: 401 });

  const license = await licenseFor(env, caller.orgId, templateId);
  if (!license) return new Response('No license for this template', { status: 402 });

  const release = await env.DB.prepare(
    'SELECT version, object_key FROM template_releases WHERE template_id = ? AND version <= ? ORDER BY version DESC LIMIT 1',
  )
    .bind(templateId, license.version_limit)
    .first<{ version: number; object_key: string }>();
  const file = release && (await env.FILES.get(release.object_key));
  if (!file) return new Response('Release is missing', { status: 404 });

  return new Response(file.body, {
    headers: {
      'content-type': 'application/zip',
      'content-length': String(file.size),
      'cache-control': 'private, no-store',
      'content-disposition': `attachment; filename="${templateId}-v${release.version}.zip"`,
    },
  });
}
