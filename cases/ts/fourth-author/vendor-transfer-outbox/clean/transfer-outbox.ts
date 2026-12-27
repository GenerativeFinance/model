interface TransferRow {
  id: string;
  vendor_ref: string;
  amount_minor: number;
  currency: string;
  provider_key: string;
}

interface Provider {
  createTransfer(input: {
    destination: string;
    amountMinor: number;
    currency: string;
    idempotencyKey: string;
  }): Promise<{ transferId: string }>;
}

export class TransferOutbox {
  private readonly db: D1Database;
  private readonly provider: Provider;

  constructor(db: D1Database, provider: Provider) {
    this.db = db;
    this.provider = provider;
  }

  async enqueue(orgId: string, bill: { id: string; vendorRef: string; amountMinor: number; currency: string }) {
    await this.db
      .prepare(
        `INSERT INTO transfers (id, org_id, vendor_ref, amount_minor, currency, provider_key, state)
         VALUES (?, ?, ?, ?, ?, ?, 'queued')
         ON CONFLICT (id) DO NOTHING`,
      )
      .bind(`bill:${bill.id}`, orgId, bill.vendorRef, bill.amountMinor, bill.currency, crypto.randomUUID())
      .run();
  }

  async flush(limit = 20): Promise<{ sent: number; failed: number }> {
    const { results } = await this.db
      .prepare(
        `SELECT id, vendor_ref, amount_minor, currency, provider_key
           FROM transfers WHERE state = 'queued' ORDER BY id LIMIT ?`,
      )
      .bind(limit)
      .all<TransferRow>();

    const tally = { sent: 0, failed: 0 };
    for (const row of results) {
      try {
        const { transferId } = await this.provider.createTransfer({
          destination: row.vendor_ref,
          amountMinor: row.amount_minor,
          currency: row.currency,
          idempotencyKey: row.provider_key,
        });
        await this.db
          .prepare("UPDATE transfers SET state = 'sent', provider_id = ? WHERE id = ? AND state = 'queued'")
          .bind(transferId, row.id)
          .run();
        tally.sent += 1;
      } catch (error) {
        console.warn('transfer stays queued', row.id, error instanceof Error ? error.message : error);
        tally.failed += 1;
      }
    }
    return tally;
  }
}
