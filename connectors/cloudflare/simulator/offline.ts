/** Block the network inside this process, so a test or demo cannot reach a real endpoint by mistake. */

import dgram from 'node:dgram';
import dns from 'node:dns';
import net from 'node:net';

const SECRET_NAME = /^(CLOUDFLARE|CF|WRANGLER|AWS|R2)_|TOKEN|SECRET|API_KEY|PASSWORD/i;

/** Returns the attempts it blocked, and a function that undoes the block. Local pipes and child processes still work. */
export function blockNetwork(): { readonly attempts: string[]; restore(): void } {
  const attempts: string[] = [];
  const originals = { connect: net.Socket.prototype.connect, lookup: dns.lookup, send: dgram.Socket.prototype.send, fetch: globalThis.fetch };
  const blocked = (what: string): never => {
    attempts.push(what);
    throw new Error(`network_blocked: ${what}`);
  };
  net.Socket.prototype.connect = function (this: net.Socket): never { return blocked('connect'); } as typeof originals.connect;
  dgram.Socket.prototype.send = (() => blocked('udp')) as typeof originals.send;
  dns.lookup = (() => blocked('dns')) as unknown as typeof originals.lookup;
  globalThis.fetch = (async () => blocked('fetch')) as typeof fetch;
  return {
    attempts,
    restore() {
      net.Socket.prototype.connect = originals.connect;
      dgram.Socket.prototype.send = originals.send;
      dns.lookup = originals.lookup;
      globalThis.fetch = originals.fetch;
    },
  };
}

/** Names of credential-like variables. The offline server refuses to start when there are any. */
export const credentialNames = (env: NodeJS.ProcessEnv = process.env): string[] =>
  Object.keys(env).filter((name) => SECRET_NAME.test(name)).sort();
