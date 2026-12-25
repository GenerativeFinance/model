import type { Principal } from "../../_lib/app.ts";

type Billing = { checkoutStatus: "open" | "complete"; settledAt: string | null };

export function studioNavigation(session: Principal) {
  const links = [{ href: "/rooms", text: "Rooms" }];
  if (session.role === "admin") links.push({ href: "/rooms/new", text: "New room" });
  return links;
}

export function billingLine({ checkoutStatus, settledAt }: Billing) {
  if (settledAt) return `Paid on ${settledAt.slice(0, 10)}`;
  if (checkoutStatus === "complete") return "Thanks, your payment is being processed";
  return "Checkout not finished";
}

export function renderStudioHeader(session: Principal, billing: Billing) {
  const links = studioNavigation(session)
    .map((link) => `<a href="${link.href}">${link.text}</a>`)
    .join(" ");
  return `<header><nav>${links}</nav><p>${billingLine(billing)}</p></header>`;
}
