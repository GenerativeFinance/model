/** Newline-delimited JSON over stdin and stdout. Stdout carries protocol messages only. */

import type { Readable, Writable } from 'node:stream';
import type { JsonRecord } from './server.ts';

export interface Receiver { receive(message: unknown): Promise<void>; close(): void }
export const MAX_LINE_BYTES = 1024 * 1024;

/** Connect a server to a pair of streams. Resolves when the client closes its end. */
export async function serveStdio(create: (send: (message: JsonRecord) => void) => Receiver, input: Readable, output: Writable, maximum = MAX_LINE_BYTES): Promise<void> {
  const send = (message: JsonRecord): void => { output.write(`${JSON.stringify(message)}\n`); };
  const server = create(send);
  const decoder = new TextDecoder('utf-8', { fatal: true });
  const reject = (code: number, message: string): void => send({ jsonrpc: '2.0', id: null, error: { code, message } });
  const line = (bytes: Buffer): void => {
    let message: unknown;
    try {
      const text = decoder.decode(bytes).trim();
      if (!text) return;
      message = JSON.parse(text);
    } catch { return reject(-32700, 'Parse error'); }
    if (Array.isArray(message)) return reject(-32600, 'Batches are not supported');
    void server.receive(message);
  };
  let pending: Buffer[] = [];
  let size = 0;
  let skipping = false; // drop the rest of an oversized line without storing it
  for await (const chunk of input as AsyncIterable<Buffer>) {
    let start = 0;
    for (;;) {
      const end = chunk.indexOf(10, start);
      const part = chunk.subarray(start, end < 0 ? undefined : end);
      if (!skipping) {
        size += part.length;
        if (size > maximum) { skipping = true; pending = []; reject(-32600, 'Message too large'); } else pending.push(part);
      }
      if (end < 0) break;
      if (!skipping) line(Buffer.concat(pending));
      pending = []; size = 0; skipping = false;
      start = end + 1;
    }
  }
  server.close();
}

/** Send stray `console` output to stderr, so a dependency cannot corrupt the protocol stream. */
export function reserveStdout(): void {
  for (const name of ['log', 'info', 'debug'] as const) console[name] = console.error;
}
