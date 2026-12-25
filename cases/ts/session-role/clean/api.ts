import { AccessError, createApp } from "../../_lib/app.ts";

export function build(store: any) {
  const app = createApp({ store });
  app.post("/v1/marketplace/listings", async (c) => {
    const session = c.get("principal");
    const member = store.memberships.find((m: any) =>
      m.userId === session.userId && m.organizationId === session.organizationId);
    if (!member || !["owner", "admin"].includes(member.role)) throw new AccessError(403, "permission_denied");
    const { title } = await c.req.json();
    store.listings.push({ organizationId: session.organizationId, title });
    return c.json({ title }, 201);
  });
  return app;
}
