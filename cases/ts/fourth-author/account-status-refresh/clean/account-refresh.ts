interface ProviderAccount {
  id: string;
  chargesEnabled: boolean;
  payoutsEnabled: boolean;
  outstanding: string[];
}

interface Deps {
  verify(rawBody: string, signature: string | null): Promise<{ type: string; accountId: string } | null>;
  provider: { getAccount(id: string): Promise<ProviderAccount> };
  sellers: { saveCapabilities(accountId: string, value: Omit<ProviderAccount, 'id'>): Promise<void> };
  lock: { exclusive<T>(name: string, work: () => Promise<T>): Promise<T> };
}

const RELEVANT = new Set(['account.updated', 'capability.updated', 'account.restricted']);

export function accountWebhook(deps: Deps) {
  return async function POST(request: Request): Promise<Response> {
    const event = await deps.verify(await request.text(), request.headers.get('provider-signature'));
    if (!event) return new Response(null, { status: 400 });
    if (!RELEVANT.has(event.type)) return new Response(null, { status: 204 });

    await deps.lock.exclusive(`provider-account:${event.accountId}`, async () => {
      const account = await deps.provider.getAccount(event.accountId);
      await deps.sellers.saveCapabilities(account.id, {
        chargesEnabled: account.chargesEnabled,
        payoutsEnabled: account.payoutsEnabled,
        outstanding: [...account.outstanding].sort(),
      });
    });
    return new Response(null, { status: 204 });
  };
}
