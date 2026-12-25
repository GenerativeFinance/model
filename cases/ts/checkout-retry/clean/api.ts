import { createHash } from "node:crypto";

export async function charge(provider: any, input: { organizationId: string; operationId: string; amountMinor: string }) {
  const idempotencyKey = createHash("sha256").update(`${input.organizationId}:${input.operationId}`).digest("hex");
  try {
    return await provider.charge({ amountMinor: input.amountMinor, idempotencyKey });
  } catch {
    return provider.charge({ amountMinor: input.amountMinor, idempotencyKey });
  }
}
