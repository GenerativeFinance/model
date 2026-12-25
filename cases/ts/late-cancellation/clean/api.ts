type Subscription = { state: string; sequence: number };

export function applyProviderEvent(subscription: Subscription, event: { state: string; sequence: number }) {
  if (event.sequence <= subscription.sequence) return "ignored";
  subscription.state = event.state;
  subscription.sequence = event.sequence;
  return "applied";
}
