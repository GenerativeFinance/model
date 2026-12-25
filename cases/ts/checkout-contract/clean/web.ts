export function checkoutRequest(listing: { id: string; priceMinor: string; currency: string }) {
  return {
    method: "POST", path: "/v1/marketplace/checkouts",
    body: { listingId: listing.id, priceMinor: listing.priceMinor, currency: listing.currency },
  };
}
