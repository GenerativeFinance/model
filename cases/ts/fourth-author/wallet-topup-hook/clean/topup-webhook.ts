interface Env {
  DB: D1Database;
  WEBHOOK_SECRET: string;
}

interface TopupEvent {
  id: string;
  type: string;
  data: { topup_id: string; wallet_id: string; amount_minor: number; currency: string };
}

const encoder = new TextEncoder();

async function signatureMatches(secret: string, body: string, hex: string | null): Promise<boolean> {
  if (!hex || !/^[0-9a-f]{64}$/.test(hex)) return false;
  const key = await crypto.subtle.importKey('raw', encoder.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, [
    'verify',
  ]);
  const given = Uint8Array.from(hex.match(/../g)!, (pair) => parseInt(pair, 16));
  return crypto.subtle.verify('HMAC', key, given, encoder.encode(body));
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    if (request.method !== 'POST') return new Response('method not allowed', { status: 405 });
    const body = await request.text();
    if (!(await signatureMatches(env.WEBHOOK_SECRET, body, request.headers.get('x-signature')))) {
      return new Response('bad signature', { status: 400 });
    }

    const event = JSON.parse(body) as TopupEvent;
    if (event.type !== 'topup.succeeded') return new Response('ignored');
    const { topup_id, wallet_id, amount_minor, currency } = event.data;

    const wallet = await env.DB.prepare('SELECT id FROM wallets WHERE id = ? AND currency = ?')
      .bind(wallet_id, currency)
      .first();
    if (!wallet) return new Response('wallet mismatch', { status: 422 });

    const entryId = `topup:${topup_id}`;
    const known = await env.DB.prepare('SELECT 1 AS seen FROM wallet_entries WHERE entry_id = ?').bind(entryId).first();
    if (known) return new Response('ok');
    await env.DB.batch([
      env.DB.prepare(
        'INSERT INTO wallet_entries (entry_id, wallet_id, topup_id, amount_minor, event_id) VALUES (?, ?, ?, ?, ?)',
      ).bind(entryId, wallet_id, topup_id, amount_minor, event.id),
      env.DB.prepare('UPDATE wallets SET balance_minor = balance_minor + ? WHERE id = ?').bind(amount_minor, wallet_id),
    ]);
    return new Response('ok');
  },
};
