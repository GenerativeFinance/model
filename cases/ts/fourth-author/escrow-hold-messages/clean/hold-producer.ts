export interface EscrowHoldMessage {
  holdId: string;
  marketplaceId: string;
  releaseAt: number;
  reason: 'delivery_window' | 'dispute_window';
}

const WINDOW_DAYS: Record<EscrowHoldMessage['reason'], number> = {
  delivery_window: 7,
  dispute_window: 30,
};

const DAY_SECONDS = 86_400;

export function buildHoldMessage(
  hold: { id: string; marketplaceId: string },
  reason: EscrowHoldMessage['reason'],
  startedAt: Date,
): EscrowHoldMessage {
  const startedSeconds = Math.floor(startedAt.getTime() / 1000);
  return {
    holdId: hold.id,
    marketplaceId: hold.marketplaceId,
    releaseAt: startedSeconds + WINDOW_DAYS[reason] * DAY_SECONDS,
    reason,
  };
}
