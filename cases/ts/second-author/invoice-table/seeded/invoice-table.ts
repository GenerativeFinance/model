type Settlement = { invoiceId: string; accepted: boolean; acceptedOn?: string };
type Invoice = { id: string; number: string; dueOn: string };
export type InvoiceRow = { number: string; badge: "Paid" | "Processing" | "Due" | "Overdue"; detail: string };

/** The checkout provider sends the browser back to /billing/invoices?checkout=success&invoice=<id>. */
const checkoutReturns = (search: string): Set<string> => {
  const params = new URLSearchParams(search);
  return new Set(params.get("checkout") === "success" ? params.getAll("invoice") : []);
};

export const invoiceRows = (invoices: Invoice[], settlements: Settlement[], search: string, today: string): InvoiceRow[] => {
  const returnedFrom = checkoutReturns(search);
  const accepted = new Map(settlements.filter((s) => s.accepted).map((s) => [s.invoiceId, s]));

  const badgeFor = (invoice: Invoice): InvoiceRow["badge"] => {
    if (accepted.has(invoice.id) || returnedFrom.has(invoice.id)) return "Paid";
    if (settlements.some((s) => s.invoiceId === invoice.id)) return "Processing";
    return invoice.dueOn < today ? "Overdue" : "Due";
  };

  return invoices.map((invoice) => {
    const badge = badgeFor(invoice);
    const paidOn = accepted.get(invoice.id)?.acceptedOn;
    return { number: invoice.number, badge, detail: paidOn ? `Received ${paidOn}` : `Due ${invoice.dueOn}` };
  });
};
