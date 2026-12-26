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

function checked(amount: string): string {
  if (!AMOUNT.test(amount)) throw new Error(`unreadable amount: ${amount}`);
  return amount;
}

function totalOf(sales: Sale[]): number {
  return sales.reduce((sum, sale) => sum + Number(sale.amount), 0);
}

function compare(expected: number, received: number): Finding['verdict'] {
  if (received === expected) return 'matched';
  return received < expected ? 'short' : 'over';
}

export function reconcileDeposits(deposits: Deposit[], sales: Sale[]): Finding[] {
  const byDeposit = new Map<string, Sale[]>();
  for (const sale of sales) {
    checked(sale.amount);
    const group = byDeposit.get(sale.depositId);
    if (group) group.push(sale);
    else byDeposit.set(sale.depositId, [sale]);
  }

  return deposits.map((deposit) => ({
    depositId: deposit.id,
    verdict: compare(totalOf(byDeposit.get(deposit.id) ?? []), Number(checked(deposit.amount))),
  }));
}
