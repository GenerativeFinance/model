export type Viewer = { userId: string; role: string };
export type ListingCard = { id: string; title: string; state: "draft" | "published" };

const PUBLISHERS = ["owner", "admin"];

export function publishButton(listing: ListingCard, viewer: Viewer) {
  const mayPublish = PUBLISHERS.includes(viewer.role);
  return {
    label: listing.state === "published" ? "Published" : "Publish listing",
    disabled: listing.state === "published" || !mayPublish,
    tooltip: mayPublish ? undefined : "Ask an administrator to publish this listing",
  };
}

export const publishRequest = (listing: ListingCard) => ({ method: "POST", path: `/listings/${listing.id}/publish` });
