export type EarningStatus = 'approved' | 'sending' | 'sent';

export interface Earning {
  id: string;
  affiliate_iban_ref: string;
  amount_minor: number;
  currency: string;
  status: EarningStatus;
}

export function earningsStore(db: D1Database, programId: string) {
  return {
    get(id: string): Promise<Earning | null> {
      return db
        .prepare(
          `SELECT id, affiliate_iban_ref, amount_minor, currency, status
             FROM affiliate_earnings WHERE id = ? AND program_id = ?`,
        )
        .bind(id, programId)
        .first<Earning>();
    },

    async move(id: string, from: EarningStatus, to: EarningStatus, bankRef: string | null = null): Promise<boolean> {
      const result = await db
        .prepare(
          `UPDATE affiliate_earnings SET status = ?, bank_ref = COALESCE(?, bank_ref)
            WHERE id = ? AND program_id = ? AND status = ?`,
        )
        .bind(to, bankRef, id, programId, from)
        .run();
      return result.meta.changes === 1;
    },
  };
}
