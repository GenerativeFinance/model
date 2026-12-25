import { AccessError, createApp } from "../../_lib/app.ts";

function requireRole(principal: any, roles: string[]) {
  if (!roles.includes(principal.role)) throw new AccessError(403, "permission_denied");
}

export function build(store: any) {
  const app = createApp({ store });
  app.put("/v1/marketplace/listings/:listingId/price", async (c) => {
    const principal = c.get("principal");
    requireRole(principal, ["owner", "admin"]);
    const { priceMinor } = await c.req.json();
    const row = store.listings.find((item: any) => item.id === c.req.param("listingId"));
    if (!row || row.organizationId !== principal.organizationId) return c.json({ error: "not_found" }, 404);
    row.priceMinor = priceMinor;
    return c.json({ id: row.id, priceMinor });
  });
  return app;
}
