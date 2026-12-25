import { createApp } from "../../_lib/app.ts";

export function build(store: any) {
  const app = createApp({ store });
  app.get("/v1/marketplace/listings/:listingId", (c) => {
    const listing = c.get("store").listings.find((row: any) => row.id === c.req.param("listingId"));
    if (!listing) return c.json({ error: "not_found" }, 404);
    return c.json(listing);
  });
  return app;
}
