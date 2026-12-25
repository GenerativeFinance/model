type Notification = {
  deliveryId: string;
  event: { id: string; type: string; walletId: string; amountMinor: number };
};

type Store = {
  balances: Map<string, number>;
  processed: Set<string>;
  journal: { walletId: string; amountMinor: number; source: string }[];
};

export const emptyStore = (): Store => ({ balances: new Map(), processed: new Set(), journal: [] });

export const makeTopupHandler = (store: Store, verify: (signature: string) => boolean) => {
  const credit = (walletId: string, amountMinor: number, source: string) => {
    store.balances.set(walletId, (store.balances.get(walletId) ?? 0) + amountMinor);
    store.journal.push({ walletId, amountMinor, source });
  };

  return (signature: string, notification: Notification) => {
    if (!verify(signature)) return { status: 401, outcome: "bad_signature" };
    const { event } = notification;
    if (event.type !== "topup.settled") return { status: 200, outcome: "ignored" };
    if (!Number.isSafeInteger(event.amountMinor) || event.amountMinor <= 0) {
      return { status: 422, outcome: "bad_amount" };
    }
    const receipt = notification.deliveryId;
    if (store.processed.has(receipt)) return { status: 200, outcome: "already_processed" };
    store.processed.add(receipt);
    credit(event.walletId, event.amountMinor, event.id);
    return { status: 200, outcome: "credited" };
  };
};
