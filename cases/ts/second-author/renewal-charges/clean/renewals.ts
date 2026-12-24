import { randomUUID } from "node:crypto";

export type Renewal = { subscriptionId: string; period: string; amountMinor: number; currency: string };
export type ChargeRequest = { amountMinor: number; currency: string; idempotencyKey: string; traceId: string };
export interface PaymentProvider { charge(request: ChargeRequest): Promise<{ chargeId: string }> }

export class ProviderTimeout extends Error {}

type Options = { attempts?: number; log?: (line: string) => void; wait?: (ms: number) => Promise<void> };

const noWait = async () => {};

export async function chargeRenewal(provider: PaymentProvider, renewal: Renewal, options: Options = {}) {
  const { attempts = 3, log = () => {}, wait = noWait } = options;
  if (!Number.isSafeInteger(renewal.amountMinor) || renewal.amountMinor <= 0) throw new RangeError("invalid_amount");
  for (let attempt = 1; ; attempt += 1) {
    const traceId = randomUUID();
    try {
      const { chargeId } = await provider.charge({
        amountMinor: renewal.amountMinor,
        currency: renewal.currency,
        idempotencyKey: `renewal:${renewal.subscriptionId}:${renewal.period}`,
        traceId,
      });
      return { chargeId, attempt };
    } catch (error) {
      if (!(error instanceof ProviderTimeout) || attempt >= attempts) throw error;
      log(`renewal ${renewal.subscriptionId} attempt ${attempt} timed out (${traceId})`);
      await wait(250 * 2 ** attempt);
    }
  }
}
