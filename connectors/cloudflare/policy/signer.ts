/**
 * Statements by the host about its own records: receipts and checkpoints. They are signed with Ed25519, so a reviewer
 * can check them with the public half alone, and whoever checks cannot forge.
 *
 * The bytes start with a context of their own. Such a signature is therefore never one of an authority: it cannot be
 * used as an approval, a profile or a halt release, even if someone registers the same key twice.
 */
import { createPrivateKey, createPublicKey, type KeyObject, sign, verify } from "node:crypto";
import { canonical, type Json } from "./canonical.ts";
import { publicKeyOf } from "./keyring.ts";
import { Denied } from "./reasons.ts";
import { closed, type Of, type Shape, text } from "./shape.ts";

const CONTEXT = "gefi.cloudflare.host-statement.v1\0";
const any: Shape<Json> = (v) => v as Json;
const KEY_ID = text(/^[a-z][a-z0-9-]{0,62}$/);
const STATEMENT = closed({ body: any, key_id: KEY_ID, signature: text(/^[0-9a-f]{128}$/) });
export type Statement = Of<typeof STATEMENT>;
const bytes = (keyId: string, body: unknown): Buffer => Buffer.from(`${CONTEXT}${keyId}\0${canonical(body)}`);

export class HostSigner {
  readonly keyId: string;
  readonly publicKey: string;
  readonly #key: KeyObject;
  /** `privateKey` is PEM. It comes from the host's vault and is never written by this package. */
  constructor(keyId: string, privateKey: string) {
    try {
      this.keyId = KEY_ID(keyId);
      this.#key = createPrivateKey(privateKey);
      this.publicKey = createPublicKey(this.#key).export({ type: "spki", format: "pem" }).toString();
      publicKeyOf(this.publicKey);
    } catch {
      throw new Denied("signature_invalid");
    }
  }
  sign(body: Json): Statement {
    return { body, key_id: this.keyId, signature: sign(null, bytes(this.keyId, body), this.#key).toString("hex") };
  }
}

/** Public keys by id. Someone without any secret can hold one of these. */
export class HostKeys {
  readonly #keys: ReadonlyMap<string, KeyObject>;
  constructor(keys: Readonly<Record<string, string>>) {
    this.#keys = new Map(Object.entries(keys).map(([id, pem]) => [id, publicKeyOf(pem)]));
  }
  verify(statement: unknown): Json {
    let s: Statement;
    let data: Buffer;
    try {
      s = STATEMENT(statement);
      data = bytes(s.key_id, s.body);
    } catch {
      throw new Denied("signature_invalid");
    }
    const key = this.#keys.get(s.key_id);
    if (!key || !verify(null, data, key, Buffer.from(s.signature, "hex"))) throw new Denied("signature_invalid");
    return s.body;
  }
}
