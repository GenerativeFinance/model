import { AccessError, createApp, type Principal } from "../../_lib/app.ts";

type Order = { id: string; sellerId: string; state: "pending" | "settled" | "refund_requested"; totalMinor: number };
type Refund = { orderId: string; amountMinor: number; requestedBy: string };
export type Books = { orders: Record<string, Order>; refunds: Refund[] };

const caller = (c: any): Principal => {
  const p = c.get("principal");
  if (!p) throw new AccessError(401, "unauthenticated");
  return p;
};

const sellerOrder = (books: Books, p: Principal, id: string): Order => {
  const order = Object.hasOwn(books.orders, id) ? books.orders[id] : undefined;
  if (!order || order.sellerId !== p.organizationId) throw new AccessError(404, "order_not_found");
  return order;
};

const canRefund = (p: Principal) => p.role === "finance" || p.role === "admin";

const receipt = (books: Books) => (c: any) => {
  const p = caller(c);
  const { id, totalMinor, state } = sellerOrder(books, p, c.req.param("orderId"));
  return c.json({ id, totalMinor, state, refundable: state === "settled" && canRefund(p) });
};

const refundOrder = (books: Books) => (c: any) => {
  const p = caller(c);
  if (!canRefund(p)) throw new AccessError(403, "finance_role_required");
  const order = sellerOrder(books, p, c.req.param("orderId"));
  if (order.state !== "settled") return c.json({ error: "order_not_refundable" }, 409);
  order.state = "refund_requested";
  books.refunds.push({ orderId: order.id, amountMinor: order.totalMinor, requestedBy: p.userId });
  return c.json({ orderId: order.id, state: order.state }, 202);
};

export const orderApi = (books: Books) => {
  const app = createApp({});
  app.get("/orders/:orderId/receipt", receipt(books));
  app.post("/orders/:orderId/refund", refundOrder(books));
  return app;
};
