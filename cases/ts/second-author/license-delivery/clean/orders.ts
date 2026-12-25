import { AccessError, createApp, type Principal } from "../../_lib/app.ts";

type OrderStatus = "awaiting_payment" | "paid" | "delivered" | "cancelled";
export type Order = { id: string; vendorOrganizationId: string; status: OrderStatus; history: string[] };

export class OrderBook {
  #orders = new Map<string, Order>();
  constructor(orders: Order[]) {
    for (const order of orders) this.#orders.set(order.id, order);
  }
  forVendor(id: string, organizationId: string): Order {
    const order = this.#orders.get(id);
    if (order?.vendorOrganizationId !== organizationId) throw new AccessError(404, "order_not_found");
    return order;
  }
}

function vendorAdmin(principal: Principal | null) {
  if (!principal) throw new AccessError(401, "unauthenticated");
  if (principal.role !== "admin") throw new AccessError(403, "vendor_admin_required");
  return principal;
}

export function vendorOrders(book: OrderBook) {
  const app = createApp({});

  app.post("/vendor/orders/:id/cancel", (c) => {
    const admin = vendorAdmin(c.get("principal"));
    const order = book.forVendor(c.req.param("id"), admin.organizationId);
    if (order.status !== "awaiting_payment") throw new AccessError(409, "order_not_cancellable");
    order.status = "cancelled";
    order.history.push(`cancelled:${admin.userId}`);
    return c.json({ id: order.id, status: order.status });
  });

  app.post("/vendor/orders/:id/deliver", (c) => {
    const admin = vendorAdmin(c.get("principal"));
    const order = book.forVendor(c.req.param("id"), admin.organizationId);
    if (order.status !== "paid") throw new AccessError(409, "order_not_paid");
    order.status = "delivered";
    order.history.push(`delivered:${admin.userId}`);
    return c.json({ id: order.id, status: order.status });
  });

  return app;
}
