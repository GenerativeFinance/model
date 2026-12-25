export type SubscriptionStatus = "trialing" | "active" | "past_due" | "canceled";

export interface SubscriptionEvent {
  subscriptionId: string;
  /** Assigned by the provider and increasing per subscription. Delivery order is not guaranteed. */
  sequence: number;
  status: SubscriptionStatus;
  seats: number;
}

export type Mirrored = { status: SubscriptionStatus; seats: number; sequence: number };

export function createSubscriptionMirror(initial: Iterable<[string, Mirrored]> = []) {
  const mirror = new Map<string, Mirrored>(initial);

  function receive(event: SubscriptionEvent): { changed: boolean } {
    if (!Number.isInteger(event.sequence) || event.seats < 0) throw new TypeError("malformed_event");
    const current = mirror.get(event.subscriptionId);
    if (current && event.sequence <= current.sequence) return { changed: false };
    mirror.set(event.subscriptionId, {
      status: event.status,
      seats: event.seats,
      sequence: event.sequence,
    });
    return { changed: current?.status !== event.status || current?.seats !== event.seats };
  }

  return {
    receive,
    get: (id: string) => mirror.get(id),
    activeSeats: () => [...mirror.values()].reduce((sum, s) => (s.status === "active" ? sum + s.seats : sum), 0),
  };
}
