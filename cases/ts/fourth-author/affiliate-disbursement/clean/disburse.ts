import type { earningsStore } from './earnings-store.ts';

interface Bank {
  sendCredit(order: { beneficiaryRef: string; amountMinor: number; currency: string; memo: string }): Promise<
    { accepted: true; bankRef: string } | { accepted: false; code: string }
  >;
}

type Store = ReturnType<typeof earningsStore>;
type Outcome = { id: string; result: 'sent' | 'skipped' | 'declined'; detail?: string };

export async function disburseOne(store: Store, bank: Bank, id: string): Promise<Outcome> {
  const earning = await store.get(id);
  if (!earning || earning.status !== 'approved') return { id, result: 'skipped' };
  if (!(await store.move(id, 'approved', 'sending'))) return { id, result: 'skipped' };

  const receipt = await bank.sendCredit({
    beneficiaryRef: earning.affiliate_iban_ref,
    amountMinor: earning.amount_minor,
    currency: earning.currency,
    memo: `Affiliate earning ${earning.id}`,
  });
  if (!receipt.accepted) {
    await store.move(id, 'sending', 'approved');
    return { id, result: 'declined', detail: receipt.code };
  }

  await store.move(id, 'sending', 'sent', receipt.bankRef);
  return { id, result: 'sent', detail: receipt.bankRef };
}

export async function disburseAll(store: Store, bank: Bank, ids: readonly string[]): Promise<Outcome[]> {
  const outcomes: Outcome[] = [];
  for (const id of new Set(ids)) outcomes.push(await disburseOne(store, bank, id));
  return outcomes;
}
