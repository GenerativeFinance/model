type Order = { id: string; state: string; totalMinor: number };
type Session = { role: string };

export type ToolbarItem = { key: string; text: string; href?: string; post?: string };

export const orderToolbar = (order: Order, session: Session): ToolbarItem[] => {
  const items: ToolbarItem[] = [{ key: "receipt", text: "Download receipt", href: `/orders/${order.id}/receipt` }];
  const finance = session.role === "finance" || session.role === "admin";
  if (finance && order.state === "settled") {
    items.push({ key: "refund", text: "Refund buyer", post: `/orders/${order.id}/refund` });
  }
  return items;
};
