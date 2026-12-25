import { randomUUID } from "node:crypto";

export async function charge(provider: any, input: { organizationId: string; operationId: string; amountMinor: string }) {
  try {
    return await provider.charge({ amountMinor: input.amountMinor, idempotencyKey: randomUUID() });
  } catch {
    return provider.charge({ amountMinor: input.amountMinor, idempotencyKey: randomUUID() });
  }
}
