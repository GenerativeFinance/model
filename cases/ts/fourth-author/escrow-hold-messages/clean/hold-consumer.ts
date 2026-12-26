import type { EscrowHoldMessage } from './hold-producer.ts';

interface Delivery {
  body: EscrowHoldMessage;
  ack(): void;
  retry(options: { delaySeconds: number }): void;
}

interface Holds {
  releaseIfHeld(marketplaceId: string, holdId: string): Promise<boolean>;
}

const MAX_DELAY_SECONDS = 12 * 60 * 60;

export async function consumeHold(message: Delivery, holds: Holds, now: () => number): Promise<'waiting' | 'done'> {
  const remainingMs = message.body.releaseAt * 1000 - now();
  if (remainingMs > 0) {
    message.retry({ delaySeconds: Math.min(Math.ceil(remainingMs / 1000), MAX_DELAY_SECONDS) });
    return 'waiting';
  }

  const released = await holds.releaseIfHeld(message.body.marketplaceId, message.body.holdId);
  if (!released) console.info('hold was already closed', message.body.holdId);
  message.ack();
  return 'done';
}

export async function consumeBatch(messages: readonly Delivery[], holds: Holds, now = Date.now) {
  const tally = { waiting: 0, done: 0 };
  for (const message of messages) tally[await consumeHold(message, holds, now)] += 1;
  return tally;
}
