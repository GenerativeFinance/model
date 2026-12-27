/** Newline-delimited JSON over stdin and stdout. Stdout carries protocol messages only. */

import type { Readable, Writable } from 'node:stream';
import type { JsonRecord } from './server.ts';

export interface Receiver { receive(message: unknown): Promise<void>; close(): void }
export const MAX_LINE_BYTES = 1024 * 1024;
/** Answers that a client may leave unread. One that reads nothing would otherwise fill the memory. */
export const MAX_UNREAD_BYTES = 16 * 1024 * 1024;
/** How long calls may take after the client has gone, so that each still gets its audit record. */
export const CLOSING_MS = 5_000;

/** Connect a server to a pair of streams. Resolves when the client has gone and its calls have ended. */
export async function serveStdio(create: (send: (message: JsonRecord) => void) => Receiver, input: Readable, output: Writable, maximum = MAX_LINE_BYTES, unread = MAX_UNREAD_BYTES): Promise<void> {
  let gone = false;
  const leave = (): void => { gone = true; input.destroy(); };
  // Writing to a client that has gone is an error of the stream. Without a listener it would end the process mid-call.
  output.on('error', leave);
  const send = (message: JsonRecord): void => {
    if (gone) return;
    output.write(`${JSON.stringify(message)}\n`);
    if (output.writableLength > unread) leave();
  };
  const server = create(send);
  const running = new Set<Promise<void>>();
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
    const work = server.receive(message).catch(() => {}).finally(() => { running.delete(work); });
    running.add(work);
  };
  let pending: Buffer[] = [];
  let size = 0;
  let skipping = false; // drop the rest of an oversized line without storing it
  try {
    for await (const chunk of input as AsyncIterable<Buffer>) read(chunk);
  } catch { gone = true; /* The other end broke off. That is an end like any other. */ }
  server.close();
  let timer: NodeJS.Timeout | undefined;
  await Promise.race([Promise.all(running), new Promise((resolve) => { timer = setTimeout(resolve, CLOSING_MS); })]);
  clearTimeout(timer);

  function read(chunk: Buffer): void {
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
}

/** Send stray `console` output to stderr, so a dependency cannot corrupt the protocol stream. */
export function reserveStdout(): void {
  for (const name of ['log', 'info', 'debug'] as const) console[name] = console.error;
}
