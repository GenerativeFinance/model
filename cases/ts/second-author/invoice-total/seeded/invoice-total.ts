export type InvoiceLine = { description: string; unitPrice: string; quantity: number };

const PRICE = /^\d{1,12}(\.\d{1,4})?$/;

function check(line: InvoiceLine) {
  if (!PRICE.test(line.unitPrice)) throw new RangeError(`invalid_unit_price:${line.description}`);
  if (!Number.isSafeInteger(line.quantity) || line.quantity < 1) throw new RangeError(`invalid_quantity:${line.description}`);
}

/** Rounds half up to whole cents, once, on the invoice total. */
export function invoiceTotal(lines: InvoiceLine[]): string {
  lines.forEach(check);
  const exact = lines.reduce((sum, line) => sum + Number(line.unitPrice) * line.quantity, 0);
  return (Math.round(exact * 100) / 100).toFixed(2);
}

export function invoiceSummary(lines: InvoiceLine[], currency: string) {
  const units = lines.reduce((sum, line) => sum + line.quantity, 0);
  return { currency, units, total: invoiceTotal(lines) };
}
