/** An event whose provider signature has already been verified by the receiver. */
export type SettlementEvent = {
  id: string;
  type: "settlement.accepted" | "settlement.pending";
  sellerId: string;
  netMinor: bigint;
};

export type Ledger = {
  balances: Map<string, bigint>;
  handled: Set<string>;
  journal: { eventId: string; sellerId: string; netMinor: bigint }[];
};

export const emptyLedger = (): Ledger => ({ balances: new Map(), handled: new Set(), journal: [] });

export function applySettlement(ledger: Ledger, event: SettlementEvent): "applied" | "ignored" {
  if (event.type !== "settlement.accepted") return "ignored";
  if (event.netMinor <= 0n) throw new RangeError("settlement_amount_must_be_positive");
  if (ledger.handled.has(event.id)) return "ignored";

  const before = ledger.balances.get(event.sellerId) ?? 0n;
  ledger.balances.set(event.sellerId, before + event.netMinor);
  ledger.journal.push({ eventId: event.id, sellerId: event.sellerId, netMinor: event.netMinor });
  ledger.handled.add(event.id);
  return "applied";
}

export function applyBatch(ledger: Ledger, events: SettlementEvent[]) {
  let applied = 0;
  for (const event of events) if (applySettlement(ledger, event) === "applied") applied += 1;
  return { received: events.length, applied };
}
