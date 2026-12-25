export type ProviderEvent = {
  id: string;
  invoiceId: string;
  kind: "payment" | "refund" | "dispute_opened" | "dispute_closed";
  version: number;
  amountMinor: number;
};

type InvoiceState = "open" | "paid" | "refunded" | "disputed";
export type Invoice = {
  id: string;
  totalMinor: number;
  state: InvoiceState;
  paidMinor: number;
  refundedMinor: number;
  disputeVersion: number;
  disputed: boolean;
};

export interface Unit {
  invoice(id: string): Promise<Invoice | undefined>;
  putInvoice(invoice: Invoice): Promise<void>;
  /** False when the event identifier is already recorded. */
  claimEvent(id: string): Promise<boolean>;
}
export interface UnitOfWork { run<T>(work: (unit: Unit) => Promise<T>): Promise<T> }

const derive = (i: Invoice): InvoiceState => {
  if (i.disputed) return "disputed";
  if (i.paidMinor < i.totalMinor) return "open";
  return i.refundedMinor >= i.paidMinor ? "refunded" : "paid";
};

// Amounts only accumulate, so payments and refunds commute. Dispute flags do not, and carry a version.
const folds: Record<ProviderEvent["kind"], (i: Invoice, e: ProviderEvent) => Invoice> = {
  payment: (i, e) => ({ ...i, paidMinor: i.paidMinor + e.amountMinor }),
  refund: (i, e) => ({ ...i, refundedMinor: i.refundedMinor + e.amountMinor }),
  dispute_opened: (i, e) => flag(i, e, true),
  dispute_closed: (i, e) => flag(i, e, false),
};

function flag(i: Invoice, e: ProviderEvent, disputed: boolean): Invoice {
  return e.version > i.disputeVersion ? { ...i, disputed, disputeVersion: e.version } : i;
}

/** The receiver has verified the provider signature; `run` rolls back everything if the work throws. */
export function createReconciler(uow: UnitOfWork) {
  return (event: ProviderEvent) => uow.run(async (unit) => {
    if (!Number.isSafeInteger(event.amountMinor) || event.amountMinor < 0) throw new RangeError("invalid_amount");
    const invoice = await unit.invoice(event.invoiceId);
    if (!invoice) throw new Error("invoice_not_found");
    if (!(await unit.claimEvent(event.id))) return { state: invoice.state, duplicate: true };
    const next = folds[event.kind](invoice, event);
    next.state = derive(next);
    await unit.putInvoice(next);
    return { state: next.state, duplicate: false };
  });
}
