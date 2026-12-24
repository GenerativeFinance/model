/**
 * Page cursors. The provider's cursor is encrypted and bound to the caller, the request and the credential in use.
 * A cursor stops working when any of them changes, so a rotation in the middle of a listing ends that listing.
 */
import { createCipheriv, createDecipheriv, randomBytes } from "node:crypto";
import { digest, strictParse } from "./canonical.ts";
import { Denied } from "./reasons.ts";
import { closed, int, text } from "./shape.ts";

const LIFETIME_SECONDS = 900;
const PAGE = closed({ next: text(/^[\x20-\x7e]{1,256}$/), until: int(0, Number.MAX_SAFE_INTEGER) });

export interface CursorBinding {
  readonly project: string;
  readonly environment: string;
  readonly principal: string;
  readonly session: string;
  readonly profile_digest: string;
  readonly epoch: number;
  readonly generation: number;
  readonly operation: string;
  readonly kind: string;
  readonly ref: string;
}

export class Cursors {
  readonly #key: Buffer;
  constructor(key: Uint8Array) {
    if (key.length !== 32) throw new Denied("signature_invalid");
    this.#key = Buffer.from(key);
  }

  seal(binding: CursorBinding, next: string, now: number): string {
    const iv = randomBytes(12);
    const cipher = createCipheriv("aes-256-gcm", this.#key, iv);
    cipher.setAAD(Buffer.from(digest({ ...binding })));
    const page = PAGE({ next, until: now + LIFETIME_SECONDS });
    const body = Buffer.concat([cipher.update(JSON.stringify(page)), cipher.final()]);
    return Buffer.concat([iv, cipher.getAuthTag(), body]).toString("base64url");
  }

  open(binding: CursorBinding, cursor: string, now: number): string {
    try {
      const raw = Buffer.from(cursor, "base64url");
      if (raw.toString("base64url") !== cursor) throw new Denied("cursor_invalid"); // One spelling only.
      const decipher = createDecipheriv("aes-256-gcm", this.#key, raw.subarray(0, 12), { authTagLength: 16 });
      decipher.setAAD(Buffer.from(digest({ ...binding })));
      decipher.setAuthTag(raw.subarray(12, 28));
      const page = PAGE(strictParse(Buffer.concat([decipher.update(raw.subarray(28)), decipher.final()])));
      if (now < page.until) return page.next;
    } catch {
      // One answer for every fault, so a caller learns nothing about what was wrong.
    }
    throw new Denied("cursor_invalid");
  }
}
