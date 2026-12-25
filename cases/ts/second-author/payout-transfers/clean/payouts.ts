import { randomUUID } from "node:crypto";

export type Payout = {
  id: string;
  destination: string;
  amountMinor: number;
  state: "queued" | "sending" | "sent";
  transferKey: string | null;
  transferId: string | null;
};

export interface PayoutRepository {
  load(id: string): Promise<Payout | undefined>;
  save(payout: Payout): Promise<void>;
}

export interface Bank {
  transfer(input: { destination: string; amountMinor: number }, headers: Record<string, string>): Promise<{ id: string }>;
}

export const payoutSender = (repository: PayoutRepository, bank: Bank, newKey: () => string = randomUUID) => {
  const begin = async (payout: Payout) => {
    payout.transferKey ??= newKey();
    payout.state = "sending";
    await repository.save(payout);
    return payout.transferKey;
  };

  /** Safe to call again for a payout left in "sending" by a crash or a lost response. */
  return async function send(id: string): Promise<Payout> {
    const payout = await repository.load(id);
    if (!payout) throw new Error("payout_not_found");
    if (payout.state === "sent") return payout;

    const key = await begin(payout);
    const transfer = await bank.transfer(
      { destination: payout.destination, amountMinor: payout.amountMinor },
      { "Idempotency-Key": key },
    );
    payout.transferId = transfer.id;
    payout.state = "sent";
    await repository.save(payout);
    return payout;
  };
};
