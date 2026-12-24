export type InvoiceLine = { description: string; unitPrice: string; quantity: number };

const PRICE = /^\d{1,12}(\.\d{1,4})?$/;

function check(line: InvoiceLine) {
  if (!PRICE.test(line.unitPrice)) throw new RangeError(`invalid_unit_price:${line.description}`);
  if (!Number.isSafeInteger(line.quantity) || line.quantity < 1) throw new RangeError(`invalid_quantity:${line.description}`);
}

function tenThousandths(price: string): bigint {
  const [whole, fraction = ""] = price.split(".");
  return BigInt(whole + fraction.padEnd(4, "0"));
}

/** Rounds half up to whole cents, once, on the invoice total. */
export function invoiceTotal(lines: InvoiceLine[]): string {
  lines.forEach(check);
  const exact = lines.reduce((sum, line) => sum + tenThousandths(line.unitPrice) * BigInt(line.quantity), 0n);
  const cents = (exact + 50n) / 100n;
  return `${cents / 100n}.${String(cents % 100n).padStart(2, "0")}`;
}

export function invoiceSummary(lines: InvoiceLine[], currency: string) {
  const units = lines.reduce((sum, line) => sum + line.quantity, 0);
  return { currency, units, total: invoiceTotal(lines) };
}
