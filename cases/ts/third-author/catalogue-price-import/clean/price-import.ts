export type ImportedPrice = { sku: string; priceCents: number; quantity: number };

const DECIMAL = /^(\d{1,9})(?:\.(\d{1,2}))?$/;

function toCents(text: string): number {
  const match = DECIMAL.exec(text.trim());
  if (!match) throw new RangeError(`unreadable price: ${text}`);
  const [, whole, fraction = ""] = match;
  return Number(whole) * 100 + Number(fraction.padEnd(2, "0"));
}

function toQuantity(text: string): number {
  const quantity = Number(text);
  if (!Number.isInteger(quantity) || quantity < 0) throw new RangeError(`unreadable quantity: ${text}`);
  return quantity;
}

export function importPriceList(csv: string): ImportedPrice[] {
  const [header, ...lines] = csv.trim().split("\n");
  const columns = header.split(",").map((name) => name.trim());
  const at = (cells: string[], name: string) => cells[columns.indexOf(name)] ?? "";
  return lines.map((line) => {
    const cells = line.split(",");
    return {
      sku: at(cells, "sku").trim(),
      priceCents: toCents(at(cells, "price")),
      quantity: toQuantity(at(cells, "quantity")),
    };
  });
}

export const stockValueCents = (prices: ImportedPrice[]) =>
  prices.reduce((total, item) => total + item.priceCents * item.quantity, 0);
