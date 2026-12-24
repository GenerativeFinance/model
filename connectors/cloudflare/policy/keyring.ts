/**
 * Authority signatures over profiles, approvals, revocations and halt releases.
 *
 * The envelope `{body, key_id, mac}` and the HMAC input are those of the model repository's `policy/signing.py`
 * (PR 86). With HMAC whoever verifies can also sign, so such a keyring must stay in the host process. An `ed25519`
 * key holds only the public half: this process can then check an approval but can never make one.
 */
import { createHmac, createPublicKey, type KeyObject, timingSafeEqual, verify as verifySignature } from "node:crypto";
import { canonical, type Json } from "./canonical.ts";
import { Denied } from "./reasons.ts";
import { closed, type Shape, text } from "./shape.ts";

export type Role = "issuer" | "reviewer" | "operator";
export type PrincipalKind = "agent" | "service" | "human";
export interface Envelope {
  readonly body: Json;
  readonly key_id: string;
  readonly mac: string;
}
interface Holder {
  readonly actor: string;
  readonly kind: PrincipalKind;
  readonly role: Role;
}
export type Key = Holder &
  ({ readonly alg: "hmac-sha256"; readonly secret: Uint8Array } | { readonly alg: "ed25519"; readonly publicKey: string });

const CONTEXT = "gefi.model.authority-signature.v1\0";
const any: Shape<Json> = (v) => v as Json;
const ENVELOPE = closed({ body: any, key_id: text(/^[a-z][a-z0-9-]{0,62}$/), mac: text(/^(?:[0-9a-f]{64}|[0-9a-f]{128})$/) });

export const signedBytes = (keyId: string, body: unknown): Buffer => Buffer.from(`${CONTEXT}${keyId}\0${canonical(body)}`);

export class Keyring {
  readonly #keys = new Map<string, Holder & { check: (data: Buffer, mac: Buffer) => boolean }>();

  constructor(keys: Readonly<Record<string, Key>>) {
    const roles = new Map<string, Role>();
    const material = new Set<string>();
    for (const [id, key] of Object.entries(keys)) {
      const actor = key.actor.toLowerCase();
      if ((roles.get(actor) ?? key.role) !== key.role) throw new Denied("role_separation_violated");
      roles.set(actor, key.role);
      // An agent never signs, and an approval is a person's act.
      if (key.kind === "agent" || (key.role === "reviewer" && key.kind !== "human"))
        throw new Denied("role_separation_violated");
      let check: (data: Buffer, mac: Buffer) => boolean;
      let same: string;
      if (key.alg === "hmac-sha256") {
        if (key.secret.length < 32) throw new Denied("signature_invalid");
        const secret = Buffer.from(key.secret);
        same = secret.toString("hex");
        check = (data, mac) => {
          const expected = createHmac("sha256", secret).update(data).digest();
          return mac.length === expected.length && timingSafeEqual(expected, mac);
        };
      } else {
        let publicKey: KeyObject;
        try {
          publicKey = createPublicKey(key.publicKey);
        } catch {
          throw new Denied("signature_invalid");
        }
        if (publicKey.asymmetricKeyType !== "ed25519") throw new Denied("signature_invalid");
        same = publicKey.export({ type: "spki", format: "pem" }).toString();
        check = (data, mac) => mac.length === 64 && verifySignature(null, data, publicKey, mac);
      }
      if (material.has(same)) throw new Denied("role_separation_violated");
      material.add(same);
      this.#keys.set(id, { actor, kind: key.kind, role: key.role, check });
    }
  }

  /** The signer and the body of a document signed with a key that holds `role`. */
  verify(envelope: unknown, role: Role): { readonly actor: string; readonly body: Json } {
    let parts: Envelope;
    let data: Buffer;
    try {
      parts = ENVELOPE(envelope);
      data = signedBytes(parts.key_id, parts.body);
    } catch {
      throw new Denied("signature_invalid");
    }
    const key = this.#keys.get(parts.key_id);
    if (!key || !key.check(data, Buffer.from(parts.mac, "hex"))) throw new Denied("signature_invalid");
    if (key.role !== role) throw new Denied("signer_role_denied");
    return { actor: key.actor, body: parts.body };
  }
}
