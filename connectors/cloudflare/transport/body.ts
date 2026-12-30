/** Read an answer without trusting its size, its length header or its content type. */
import { createHash } from "node:crypto";
import { ConnectorError } from "../contracts/v1/errors.ts";
import type { Json } from "../contracts/v1/canonical.ts";
import type { ProviderResponse } from "../contracts/v1/ports.ts";
import type { Deadline } from "./clock.ts";

// Bytes alone do not bound iterator work or retained chunk objects, especially for empty chunks.
export const MAX_BODY_CHUNKS = 16_384;

/** Release a body without letting a synchronous throw or stalled cleanup replace the primary result. */
export function discard(iterator: AsyncIterator<Uint8Array>): void {
  void Promise.resolve().then(() => iterator.return?.()).catch(() => undefined);
}

export function contentLength(headers: Readonly<Record<string, string>>): number | null {
  const declared = headers["content-length"];
  return declared !== undefined && /^\d+$/.test(declared) ? Number(declared) : null;
}

export async function readBody(response: ProviderResponse, limit: number, deadline: Deadline): Promise<Buffer> {
  const length = contentLength(response.headers);
  const iterator = response.body[Symbol.asyncIterator]();
  const chunks: Uint8Array[] = [];
  let size = 0;
  let fragments = 0;
  let finished = false;
  try {
    if (length !== null && length > limit) throw new ConnectorError("response_too_large");
    for (;;) {
      const next = await deadline.race(iterator.next());
      if (next.done) break;
      size += next.value.byteLength;
      if (size > limit || ++fragments > MAX_BODY_CHUNKS) throw new ConnectorError("response_too_large");
      if (next.value.byteLength) chunks.push(next.value);
    }
    finished = true;
  } catch (error) {
    if (error instanceof ConnectorError) throw error;
    throw new ConnectorError("response_interrupted", { cause: error });
  } finally {
    // Not awaited: a source that hangs must not hold the call after it was given up.
    if (!finished) discard(iterator);
  }
  // Compressed answers are decoded on the way in, so their declared length counts other bytes.
  if (length !== null && !response.headers["content-encoding"] && size !== length) throw new ConnectorError("response_interrupted");
  return Buffer.concat(chunks, size);
}

export const mediaType = (headers: Readonly<Record<string, string>>): string =>
  (headers["content-type"] ?? "").split(";")[0]?.trim().toLowerCase() ?? "";

export function parseJson(body: Buffer): Json {
  let text: string;
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(body);
  } catch {
    throw new ConnectorError("provider_schema_changed");
  }
  try {
    return JSON.parse(text, (key, value: unknown) => {
      if (key === "__proto__" || (typeof value === "number" && !Number.isFinite(value))) {
        throw new ConnectorError("provider_schema_changed");
      }
      return value;
    }) as Json;
  } catch (error) {
    if (error instanceof ConnectorError) throw error;
    throw new ConnectorError("response_interrupted", { cause: error });
  }
}

/** Digest of each part of a multipart answer. The parts themselves are dropped. */
export function digestMultipart(body: Buffer, contentType: string): Json {
  const boundary = /;\s*boundary=(?:"([^"\r\n]{1,70})"|([^\s;"]{1,70}))/i.exec(contentType);
  const name = boundary?.[1] ?? boundary?.[2];
  if (!name) throw new ConnectorError("provider_schema_changed");
  const delimiter = Buffer.from(`\r\n--${name}`);
  const data = Buffer.concat([Buffer.from("\r\n"), body]);
  const parts: { name: string; contentDigest: string; bytes: number }[] = [];
  let at = data.indexOf(delimiter);
  if (at < 0) throw new ConnectorError("provider_schema_changed");
  for (;;) {
    const start = at + delimiter.length;
    if (data.subarray(start, start + 2).toString("latin1") === "--") break;
    const next = data.indexOf(delimiter, start);
    // The closing delimiter is missing, so the end of the answer is missing.
    if (next < 0) throw new ConnectorError("response_interrupted");
    const part = data.subarray(start, next);
    const split = part.indexOf("\r\n\r\n");
    const head = split < 0 ? "" : part.subarray(0, split).toString("utf8");
    const partName = /^content-disposition:[^\r\n]*;\s*name="([^"\r\n]{1,256})"/im.exec(head)?.[1];
    if (split < 0 || partName === undefined || parts.length >= 1000) throw new ConnectorError("provider_schema_changed");
    const content = part.subarray(split + 4);
    parts.push({ name: partName, contentDigest: createHash("sha256").update(content).digest("hex"), bytes: content.length });
    at = next;
  }
  return parts.sort((a, b) => (a.name < b.name ? -1 : 1));
}
