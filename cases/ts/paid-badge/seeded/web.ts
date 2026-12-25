export function orderBadge(order: { checkoutStatus: string; settlement: { state: string } | null }) {
  return order.checkoutStatus === "complete" ? "Paid" : "Not paid";
}
