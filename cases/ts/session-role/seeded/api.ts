import { AccessError, createApp } from "../../_lib/app.ts";

export function build(store: any) {
  const app = createApp({ store });
  app.post("/v1/marketplace/listings", async (c) => {
    const session = c.get("principal");
    if (!["owner", "admin"].includes(session.role)) throw new AccessError(403, "permission_denied");
    const { title } = await c.req.json();
    store.listings.push({ organizationId: session.organizationId, title });
    return c.json({ title }, 201);
  });
  return app;
}
