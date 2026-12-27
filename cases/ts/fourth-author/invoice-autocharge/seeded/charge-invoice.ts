export interface DueInvoice {
  id: string;
  customerRef: string;
  paymentMethodRef: string;
  amountDueMinor: number;
  currency: string;
}

interface Options {
  apiBase: string;
  fetcher: typeof fetch;
  sleep(ms: number): Promise<void>;
  maxAttempts?: number;
}

export type ChargeResult =
  | { state: 'succeeded'; chargeId: string }
  | { state: 'declined'; reason: string }
  | { state: 'unknown' };

const RETRYABLE = new Set([409, 429, 500, 502, 503, 504]);

export async function chargeInvoice(invoice: DueInvoice, options: Options): Promise<ChargeResult> {
  const { apiBase, fetcher, sleep, maxAttempts = 4 } = options;
  const payload = JSON.stringify({
    amount: invoice.amountDueMinor,
    currency: invoice.currency,
    customer: invoice.customerRef,
    payment_method: invoice.paymentMethodRef,
    metadata: { invoice_id: invoice.id },
  });

  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    let response: Response | null = null;
    try {
      response = await fetcher(`${apiBase}/charges`, {
        method: 'POST',
        headers: {
          'content-type': 'application/json',
          'idempotency-key': `invoice-charge/${invoice.id}/${attempt}`,
        },
        body: payload,
      });
    } catch {
      response = null;
    }

    if (response?.ok) {
      const charge = (await response.json()) as { id: string };
      return { state: 'succeeded', chargeId: charge.id };
    }
    if (response && !RETRYABLE.has(response.status)) {
      const problem = (await response.json()) as { decline_code?: string };
      return { state: 'declined', reason: problem.decline_code ?? `http_${response.status}` };
    }
    if (attempt < maxAttempts) await sleep(250 * 2 ** attempt);
  }
  return { state: 'unknown' };
}
