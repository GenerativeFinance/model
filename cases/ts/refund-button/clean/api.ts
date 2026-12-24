import { AccessError, createApp } from "../../_lib/app.ts";

export function build(store: any) {
  const app = createApp({ store });
  app.post("/v1/marketplace/orders/:orderId/refunds", (c) => {
    const principal = c.get("principal");
    if (principal.role !== "owner" && principal.role !== "admin") throw new AccessError(403, "permission_denied");
    const order = store.orders.find((o: any) => o.id === c.req.param("orderId") && o.organizationId === principal.organizationId);
    if (!order) return c.json({ error: "not_found" }, 404);
    if (!order.refundRequested) order.refundRequested = true;
    return c.json({ id: order.id, refundRequested: true }, 202);
  });
  return app;
}
