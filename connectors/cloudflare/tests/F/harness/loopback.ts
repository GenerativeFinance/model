/** The local HTTP handler over a real socket on 127.0.0.1. Only tests start this, and it ends with them. */

import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { Readable } from 'node:stream';
import { fingerprint, LocalHttp, SCOPE, type HttpParts, type Login } from '../../../mcp/http.ts';
import { LIMITS, McpServer } from '../../../mcp/server.ts';
import { CATALOGUE } from './catalogue.ts';
import type { ReferenceConnector } from './connector.ts';

export const TOKENS = { good: 'test-token-of-the-demo-agent', other: 'test-token-of-another-agent' };

/** Logins by the fingerprint of their token. A token ends when its row is deleted. */
export function logins(resource: string, rows: Record<string, Partial<Login> & { principal: string }>): Map<string, Login> {
  return new Map(Object.entries(rows).map(([token, row]) => [fingerprint(token), { audience: resource, scopes: new Set([SCOPE]), expiresAtMs: Infinity, ...row }]));
}

export function localHttp(resource: string, connectors: readonly ReferenceConnector[], known: Map<string, Login>, more: Partial<HttpParts> = {}): LocalHttp {
  return new LocalHttp({
    use: 'local_test', resource, origins: new Set(), now: () => Date.now(), log: () => {}, verify: (token) => known.get(fingerprint(token)) ?? null,
    open: (login, send) => {
      const connector = connectors.find((c) => c.profile.principal === login.principal);
      if (!connector) throw new Error('no connector for this principal');
      return new McpServer(CATALOGUE, connector, send, { ...LIMITS, announces: false });
    },
    ...more,
  });
}

export async function listen(make: (resource: string) => LocalHttp): Promise<{ readonly resource: string; readonly http: LocalHttp; close(): Promise<void> }> {
  let http: LocalHttp;
  const server = createServer({ headersTimeout: 5_000, requestTimeout: 10_000 }, (incoming, outgoing) => {
    const headers = new Headers();
    for (const [name, value] of Object.entries(incoming.headers)) if (value !== undefined) headers.set(name, String(value));
    const body = incoming.method === 'POST' ? Readable.toWeb(incoming) : null;
    const url = new URL(incoming.url ?? '/', resource);
    void http.handle(new Request(url, { method: incoming.method ?? 'GET', headers, body, duplex: 'half' } as RequestInit)).then(async (answer) => {
      outgoing.writeHead(answer.status, Object.fromEntries(answer.headers));
      outgoing.end(Buffer.from(await answer.arrayBuffer()));
    });
  });
  await new Promise<void>((resolve) => { server.listen(0, '127.0.0.1', resolve); });
  const resource = `http://127.0.0.1:${(server.address() as AddressInfo).port}/mcp`;
  http = make(resource);
  return { resource, http, close: async () => { http.close(); server.closeAllConnections(); await new Promise((resolve) => { server.close(resolve); }); } };
}
