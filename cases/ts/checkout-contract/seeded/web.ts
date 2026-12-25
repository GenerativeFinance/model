export function checkoutRequest(listing: { id: string; priceMinor: string; currency: string }) {
  return {
    method: "POST", path: "/v1/marketplace/checkouts",
    body: { listingId: listing.id, price: listing.priceMinor, currency: listing.currency },
  };
}
