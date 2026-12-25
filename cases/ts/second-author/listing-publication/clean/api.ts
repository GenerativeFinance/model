import { createApp, type Principal } from "../../_lib/app.ts";

export type Listing = { id: string; sellerOrganizationId: string; title: string; state: "draft" | "published"; publishedBy?: string };

export function listingApi(listings: Listing[]) {
  const app = createApp({});

  app.get("/listings", (c) => c.json(listings.filter((l) => l.state === "published").map(({ id, title }) => ({ id, title }))));

  app.post("/listings/:listingId/publish", (c) => {
    const principal: Principal | null = c.get("principal");
    if (!principal) return c.json({ error: "authentication_required" }, 401);
    if (!["owner", "admin"].includes(principal.role)) return c.json({ error: "publisher_role_required" }, 403);
    const listing = listings.find((l) => l.id === c.req.param("listingId"));
    if (listing?.sellerOrganizationId !== principal.organizationId) return c.json({ error: "listing_not_found" }, 404);
    if (listing.state !== "draft") return c.json({ error: "listing_not_draft" }, 409);
    listing.state = "published";
    listing.publishedBy = principal.userId;
    return c.json({ id: listing.id, state: listing.state });
  });

  return app;
}
