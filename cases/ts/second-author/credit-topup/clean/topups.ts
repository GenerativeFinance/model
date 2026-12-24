export interface Tx {
  /** Returns the number of rows written; a row whose primary key exists is left alone. */
  insertOrIgnore(table: string, row: Record<string, unknown>): Promise<number>;
  increment(table: string, key: string, column: string, by: number): Promise<void>;
  selectOne(table: string, key: string): Promise<Record<string, any> | undefined>;
}
export interface Database { transaction<T>(work: (tx: Tx) => Promise<T>): Promise<T> }

type TopUp = { paymentId: string; checkoutId: string; amountMinor: number; currency: string };

const CREDITS_PER_MINOR_UNIT = 10;

export class TopUpProcessor {
  db: Database;
  constructor(db: Database) { this.db = db; }

  /** Called by the queue consumer, which delivers each accepted payment at least once. */
  async onPaymentAccepted(message: TopUp) {
    return this.db.transaction(async (tx) => {
      const checkout = await tx.selectOne("checkouts", message.checkoutId);
      if (!checkout) throw new Error("checkout_missing");
      if (checkout.amount_minor !== message.amountMinor || checkout.currency !== message.currency) {
        throw new Error("payment_does_not_match_checkout");
      }
      const written = await tx.insertOrIgnore("payment_receipts", {
        id: message.paymentId,
        checkout_id: message.checkoutId,
        organization_id: checkout.organization_id,
        amount_minor: message.amountMinor,
      });
      if (written === 0) return { credited: 0 };
      const credits = message.amountMinor * CREDITS_PER_MINOR_UNIT;
      await tx.increment("credit_accounts", checkout.organization_id, "balance", credits);
      return { credited: credits };
    });
  }
}
