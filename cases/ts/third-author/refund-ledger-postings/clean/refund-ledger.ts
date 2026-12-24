type RefundEvent = { eventId: string; paymentId: string; minorUnits: bigint; occurredAt: number };
type Posting = RefundEvent & { postedAt: number };

class UniqueViolation extends Error {}

class PostingTable {
  private rows = new Map<string, Posting>();

  insert(row: Posting) {
    if (this.rows.has(row.eventId)) throw new UniqueViolation(row.eventId);
    this.rows.set(row.eventId, row);
  }

  forPayment(paymentId: string) {
    return [...this.rows.values()].filter((row) => row.paymentId === paymentId);
  }
}

export class RefundLedger {
  private postings = new PostingTable();
  private clock: () => number;

  constructor(clock: () => number = Date.now) {
    this.clock = clock;
  }

  onRefund(event: RefundEvent) {
    try {
      this.postings.insert({ ...event, postedAt: this.clock() });
      return "posted";
    } catch (error) {
      if (error instanceof UniqueViolation) return "duplicate";
      throw error;
    }
  }

  summary(paymentId: string) {
    const rows = this.postings.forPayment(paymentId);
    return {
      refunded: rows.reduce((sum, row) => sum + row.minorUnits, 0n),
      lastRefundAt: rows.reduce<number | null>(
        (latest, row) => (latest === null || row.occurredAt > latest ? row.occurredAt : latest),
        null,
      ),
    };
  }
}
