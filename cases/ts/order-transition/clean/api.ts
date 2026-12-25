import { createApp } from "../../_lib/app.ts";

const next: Record<string, string[]> = { pending: ["paid", "canceled"], paid: ["fulfilled", "refunded"] };

export function advance(order: any, target: string) {
  if (!next[order.status]?.includes(target)) return false;
  order.status = target;
  return true;
}

export function build(store: any) {
  const app = createApp({ store });
  app.post("/internal/orders/:orderId/advance", async (c) => {
    const { target, organizationId } = c.get("principal").role === "service" ? await c.req.json() : { target: "", organizationId: "" };
    const order = store.orders.find((o: any) => o.id === c.req.param("orderId") && o.organizationId === organizationId);
    if (!order) return c.json({ error: "not_found" }, 404);
    return advance(order, target) ? c.json(order) : c.json({ error: "invalid_transition" }, 409);
  });
  return app;
}
