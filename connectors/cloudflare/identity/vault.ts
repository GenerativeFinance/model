/** Where credentials come from. Only the synthetic vault exists here. No real vault, token or network is used. */
import { randomBytes } from "node:crypto";
import { inspect } from "node:util";
import { Denied } from "../policy/reasons.ts";
import type { CredentialRole } from "../policy/operations.ts";
import type { Env } from "../policy/shape.ts";

/** A secret that cannot be printed, serialized, compared or copied by accident. */
export class Secret {
  #value: string | null;
  constructor(value: string) {
    this.#value = value;
  }
  /** Run `fn` with the raw value. The provider adapter is the only intended caller. */
  use<T>(fn: (raw: string) => T): T {
    if (this.#value === null) throw new Denied("credential_unavailable");
    return fn(this.#value);
  }
  destroy(): void {
    this.#value = null;
  }
  toString(): string {
    return "[secret]";
  }
  toJSON(): string {
    return "[secret]";
  }
  [Symbol.toPrimitive](): string {
    return "[secret]";
  }
  [inspect.custom](): string {
    return "[secret]";
  }
}

/** What an administrator recorded when the credential was made. It holds no secret. */
export interface CredentialRecord {
  readonly handle: string;
  readonly generation: number;
  readonly type: "account_token" | "user_token";
  readonly project: string;
  readonly environment: Env;
  readonly role: CredentialRole;
  readonly account: string;
  readonly zones: readonly string[];
  readonly permissions: readonly string[];
  readonly not_before: number;
  readonly expires_at: number;
}

export interface Vault {
  /** The current record, or null. `generation` grows with every rotation. */
  describe(handle: string): Promise<CredentialRecord | null>;
  /** The secret of exactly this generation, or null when it was rotated or withdrawn. */
  open(handle: string, generation: number): Promise<Secret | null>;
  /** The record of a generation that was replaced a moment ago and may still finish what it began. A vault may have none. */
  finishing?(handle: string, generation: number): Promise<CredentialRecord | null>;
}

/** Fake credentials that are made at run time and never written to a file. */
export class SyntheticVault implements Vault {
  readonly #items = new Map<string, { record: CredentialRecord; raw: string }>();
  readonly #generations = new Map<string, number>();
  down = false;

  put(record: Omit<CredentialRecord, "generation">): CredentialRecord {
    const generation = (this.#generations.get(record.handle) ?? 0) + 1;
    const full = Object.freeze({ ...record, generation });
    this.#items.set(record.handle, { record: full, raw: `synthetic-${randomBytes(24).toString("hex")}` });
    this.#generations.set(record.handle, generation);
    return full;
  }
  rotate(handle: string): CredentialRecord {
    const old = this.#items.get(handle)?.record;
    if (!old) throw new Denied("credential_unavailable");
    return this.put(old);
  }
  withdraw(handle: string): void {
    this.#items.delete(handle);
  }
  describe(handle: string): Promise<CredentialRecord | null> {
    if (this.down) return Promise.reject(new Error("vault is down"));
    return Promise.resolve(this.#items.get(handle)?.record ?? null);
  }
  open(handle: string, generation: number): Promise<Secret | null> {
    if (this.down) return Promise.reject(new Error("vault is down"));
    const item = this.#items.get(handle);
    return Promise.resolve(item?.record.generation === generation ? new Secret(item.raw) : null);
  }
  /** For leak tests only: every raw value that this vault ever made and still holds. */
  canaries(): string[] {
    return [...this.#items.values()].map((i) => i.raw);
  }
}
