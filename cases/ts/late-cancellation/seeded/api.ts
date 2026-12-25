type Subscription = { state: string; sequence: number };

export function applyProviderEvent(subscription: Subscription, event: { state: string; sequence: number }) {
  subscription.state = event.state;
  subscription.sequence = event.sequence;
  return "applied";
}
