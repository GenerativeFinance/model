export interface Sale {
  reference: string;
  depositId: string;
  amount: string;
}

export interface Deposit {
  id: string;
  amount: string;
}

export interface Finding {
  depositId: string;
  verdict: 'matched' | 'short' | 'over';
}

const AMOUNT = /^(\d{1,12})\.(\d{2})$/;

function cents(amount: string): bigint {
  const parts = AMOUNT.exec(amount);
  if (!parts) throw new Error(`unreadable amount: ${amount}`);
  return BigInt(parts[1] + parts[2]);
}

function totalOf(sales: Sale[]): bigint {
  return sales.reduce((sum, sale) => sum + cents(sale.amount), 0n);
}

function compare(expected: bigint, received: bigint): Finding['verdict'] {
  if (received === expected) return 'matched';
  return received < expected ? 'short' : 'over';
}

export function reconcileDeposits(deposits: Deposit[], sales: Sale[]): Finding[] {
  const byDeposit = new Map<string, Sale[]>();
  for (const sale of sales) {
    const group = byDeposit.get(sale.depositId);
    if (group) group.push(sale);
    else byDeposit.set(sale.depositId, [sale]);
  }

  return deposits.map((deposit) => ({
    depositId: deposit.id,
    verdict: compare(totalOf(byDeposit.get(deposit.id) ?? []), cents(deposit.amount)),
  }));
}
