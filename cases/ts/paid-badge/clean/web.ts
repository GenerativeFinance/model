export function orderBadge(order: { checkoutStatus: string; settlement: { state: string } | null }) {
  if (order.settlement?.state === "accepted") return "Paid";
  return order.checkoutStatus === "complete" ? "Payment being confirmed" : "Not paid";
}
