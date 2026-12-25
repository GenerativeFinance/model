export function settle(store: any, event: { id: string; orderId: string; amountMinor: string }) {
  store.ledger.push({ eventId: event.id, orderId: event.orderId, amountMinor: event.amountMinor });
  return "settled";
}
