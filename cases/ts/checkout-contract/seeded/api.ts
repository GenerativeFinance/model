import { AccessError, createApp } from "../../_lib/app.ts";

const FIELDS = ["listingId", "priceMinor", "currency"];

export function build(store: any) {
  const app = createApp({ store });
  app.post("/v1/marketplace/checkouts", async (c) => {
    const { organizationId, role } = c.get("principal");
    if (role === "viewer") throw new AccessError(403, "permission_denied");
    const body = await c.req.json();
    if (Object.keys(body).sort().join() !== [...FIELDS].sort().join()) return c.json({ error: "invalid_request" }, 422);
    store.checkouts.push({ ...body, organizationId });
    return c.json({ accepted: true }, 201);
  });
  return app;
}
