export function settle(store: any, event: { id: string; orderId: string; amountMinor: string }) {
  if (store.ledger.some((entry: any) => entry.eventId === event.id)) return "duplicate";
  store.ledger.push({ eventId: event.id, orderId: event.orderId, amountMinor: event.amountMinor });
  return "settled";
}
