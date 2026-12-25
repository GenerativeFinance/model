import { AccessError, createApp, type Principal } from "../../_lib/app.ts";

export type Endpoint = { id: string; organizationId: string; url: string; events: string[]; createdBy: string };

const MANAGERS = new Set(["owner", "admin"]);

function manager(c: { get(name: string): any }): Principal {
  const principal: Principal | null = c.get("principal");
  if (!principal) throw new AccessError(401, "authentication_required");
  if (!MANAGERS.has(principal.role)) throw new AccessError(403, "manager_required");
  return principal;
}

export function webhookApi(endpoints: Map<string, Endpoint>, nextId: () => string) {
  const app = createApp({});

  app.get("/webhooks", (c) => {
    const { organizationId } = manager(c);
    return c.json([...endpoints.values()].filter((row) => row.organizationId === organizationId));
  });

  app.post("/webhooks", async (c) => {
    const principal = manager(c);
    const body = await c.req.json();
    if (typeof body.url !== "string" || !body.url.startsWith("https://")) return c.json({ error: "https_url_required" }, 400);
    const endpoint: Endpoint = {
      id: nextId(),
      organizationId: principal.organizationId,
      url: body.url,
      events: Array.isArray(body.events) ? body.events.map(String) : [],
      createdBy: principal.userId,
    };
    endpoints.set(endpoint.id, endpoint);
    return c.json(endpoint, 201);
  });

  app.delete("/webhooks/:endpointId", (c) => {
    const principal = manager(c);
    const endpoint = endpoints.get(c.req.param("endpointId"));
    if (!endpoint || endpoint.organizationId !== principal.organizationId) return c.json({ error: "endpoint_not_found" }, 404);
    endpoints.delete(endpoint.id);
    return c.json({ id: endpoint.id, deletedBy: principal.userId });
  });

  return app;
}
