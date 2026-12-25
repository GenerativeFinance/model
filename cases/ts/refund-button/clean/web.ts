export function refundAction(viewer: { role: string }, order: { id: string }) {
  const allowed = viewer.role === "owner" || viewer.role === "admin";
  return {
    label: "Refund", disabled: !allowed,
    request: { method: "POST", path: `/v1/marketplace/orders/${order.id}/refunds` },
  };
}
