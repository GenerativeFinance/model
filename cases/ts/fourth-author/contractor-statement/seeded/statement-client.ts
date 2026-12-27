export interface NetPayment {
  contractorId: string;
  amountMinor: number;
  currency: string;
}

type Json = Record<string, unknown>;

function integer(value: unknown, field: string): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value)) throw new Error(`statement.${field} is not an integer`);
  return value;
}

function toPayment(raw: Json): NetPayment {
  const gross = integer(raw.grossMinor, 'grossMinor');
  const withholding = integer(raw.withholdingMinor ?? 0, 'withholdingMinor');
  if (withholding > gross) throw new Error('withholding exceeds gross');
  return {
    contractorId: String(raw.contractorId),
    amountMinor: gross - withholding,
    currency: String(raw.currency),
  };
}

export async function fetchNetPayments(
  call: (path: string) => Promise<Response>,
  period: string,
): Promise<NetPayment[]> {
  const response = await call(`/v2/statements?period=${encodeURIComponent(period)}`);
  if (!response.ok) throw new Error(`statements request failed with ${response.status}`);
  const body = (await response.json()) as { statements: Json[] };
  return body.statements.map(toPayment).filter((payment) => payment.amountMinor > 0);
}
