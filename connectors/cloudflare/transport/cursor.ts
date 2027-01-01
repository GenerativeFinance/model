/**
 * Continuation cursors. They are encrypted, because they hold provider cursors, and bound to the caller, the scope, the
 * filter, the policy and the registry, so a cursor from any other request fails to open.
 */
import { createCipheriv, createDecipheriv, randomBytes } from "node:crypto";
import { ConnectorError } from "../contracts/v1/errors.ts";

export const CURSOR_TTL_MS = 10 * 60 * 1000;

export interface Position {
  /** Where the next request starts: a page number, a provider cursor, or an offset. Null at the start. */
  readonly at: string | null;
  /** Items of that page that were already returned. */
  readonly skip: number;
  /** Short digests of provider cursors seen so far, to stop loops across calls. */
  readonly seen: readonly string[];
  /** Raw provider items read so far, to compare with the provider's total. */
  readonly read: number;
  /** Total or revision reported at the start, to notice that the list changed. */
  readonly mark: string | null;
  /** Digest of a provider page that will be read again before applying an intra-page offset. */
  readonly pageMark?: string | null;
  /** Page count first declared by a numbered endpoint. */
  readonly pageCount?: number;
  /** A bounded tail of previously returned scoped identities, to notice overlap across calls. */
  readonly recent?: readonly string[];
}
export const START: Position = { at: null, skip: 0, seen: [], read: 0, mark: null };

export class CursorSealer {
  readonly #key: Uint8Array;
  constructor(key: Uint8Array) {
    if (key.length !== 32) throw new TypeError("the cursor key must have 32 bytes");
    this.#key = Uint8Array.from(key);
  }

  seal(position: Position, binding: string, nowMs: number): string {
    const nonce = randomBytes(12);
    const cipher = createCipheriv("aes-256-gcm", this.#key, nonce);
    cipher.setAAD(Buffer.from(binding));
    const text = JSON.stringify([1, nowMs + CURSOR_TTL_MS, position]);
    return Buffer.concat([nonce, cipher.update(text, "utf8"), cipher.final(), cipher.getAuthTag()]).toString("base64url");
  }

  open(cursor: string, binding: string, nowMs: number): Position {
    const raw = Buffer.from(cursor, "base64url");
    // Two spellings of the same bytes must not both work.
    if (raw.length < 29 || raw.toString("base64url") !== cursor) throw new ConnectorError("cursor_invalid");
    let parsed: unknown;
    try {
      const decipher = createDecipheriv("aes-256-gcm", this.#key, raw.subarray(0, 12), { authTagLength: 16 });
      decipher.setAAD(Buffer.from(binding));
      decipher.setAuthTag(raw.subarray(-16));
      parsed = JSON.parse(Buffer.concat([decipher.update(raw.subarray(12, -16)), decipher.final()]).toString("utf8"));
    } catch {
      throw new ConnectorError("cursor_invalid");
    }
    const [version, expiresAt, position] = parsed as [number, number, Position];
    if (version !== 1) throw new ConnectorError("cursor_invalid");
    if (nowMs >= expiresAt) throw new ConnectorError("cursor_expired");
    return position;
  }
}
