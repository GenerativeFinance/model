import { AccessError, createApp, type Principal } from "../../_lib/app.ts";

export interface ApiKey { id: string; organizationId: string; label: string; revokedAt: string | null; revokedBy?: string }

function signedIn(value: Principal | null): Principal {
  if (value === null) throw new AccessError(401, "authentication_required");
  return value;
}

function requireRole(principal: Principal, ...roles: string[]) {
  if (!roles.includes(principal.role)) throw new AccessError(403, "insufficient_role");
}

export function registerApiKeys(keys: ApiKey[], now: () => Date) {
  const app = createApp({});

  function find(principal: Principal, id: string) {
    const key = keys.find((k) => k.id === id && k.organizationId === principal.organizationId);
    if (!key) throw new AccessError(404, "api_key_not_found");
    return key;
  }

  app.get("/api-keys/:keyId", (c) => {
    const key = find(signedIn(c.get("principal")), c.req.param("keyId"));
    return c.json({ id: key.id, label: key.label, active: key.revokedAt === null });
  });

  app.put("/api-keys/:keyId/label", async (c) => {
    const principal = signedIn(c.get("principal"));
    requireRole(principal, "owner", "admin");
    const key = find(principal, c.req.param("keyId"));
    const { label } = await c.req.json();
    if (typeof label !== "string" || label.trim() === "") return c.json({ error: "label_required" }, 400);
    key.label = label.trim();
    return c.json({ id: key.id, label: key.label });
  });

  app.post("/api-keys/:keyId/revoke", (c) => {
    const principal = signedIn(c.get("principal"));
    requireRole(principal, "owner", "admin");
    const key = find(principal, c.req.param("keyId"));
    if (key.revokedAt) return c.json({ id: key.id, revokedAt: key.revokedAt });
    key.revokedAt = now().toISOString();
    key.revokedBy = principal.userId;
    return c.json({ id: key.id, revokedAt: key.revokedAt });
  });

  return app;
}
