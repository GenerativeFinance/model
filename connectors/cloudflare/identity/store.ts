/**
 * A vault adapter on local storage, for tests and for trying out a rotation. It takes synthetic secrets only.
 *
 * Each generation of a credential is one sealed row (AES-256-GCM). The seal covers the record, the state and the secret
 * together with handle and generation, so nobody can edit a row, move it or give an old secret a new record. An older
 * copy of the whole file is not noticed here. The ledger's list of withdrawn generations is what stops that.
 *
 *   staged -> current -> retiring -> withdrawn, or staged -> withdrawn
 *
 * Every step is one transaction. A process that dies leaves one of these states and never two current generations.
 */
import { createCipheriv, createDecipheriv, randomBytes } from "node:crypto";
import { closeSync, existsSync, openSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { canonical, strictParse } from "../policy/canonical.ts";
import { ROLES } from "../policy/operations.ts";
import { Denied } from "../policy/reasons.ts";
import { closed, ENV, int, list, NAME, nullable, type Of, oneOf, text } from "../policy/shape.ts";
import { type CredentialRecord, Secret, type Vault } from "./vault.ts";

const COUNT = int(0, Number.MAX_SAFE_INTEGER);
const RECORD = closed({
  handle: text(/^vault:\/\/[a-z0-9/-]{1,200}$/), generation: int(1, 1_000_000), type: oneOf("account_token", "user_token"), project: NAME, environment: ENV, role: oneOf(...ROLES),
  account: text(/^[0-9a-f]{32}$/), zones: list(text(/^[0-9a-f]{32}$/), 1000), permissions: list(text(/^[A-Za-z0-9 :._-]{1,128}$/), 200), not_before: COUNT, expires_at: COUNT,
}); // prettier-ignore
const STATES = ["staged", "current", "retiring", "withdrawn"] as const;
export type CredentialState = (typeof STATES)[number];
const ITEM = closed({
  contract: oneOf("gefi.cloudflare.stored-credential.v1"), record: RECORD, state: oneOf(...STATES),
  /** When a retiring generation ends. */
  until: nullable(COUNT),
  /** When its permissions were last compared with what the provider says. */
  checked_at: nullable(COUNT),
  /** Whether the provider confirmed that a withdrawn token is gone there too. */
  revoked: oneOf("no", "yes"),
  secret: nullable(text(/^synthetic-[0-9a-f]{32,128}$/)),
}); // prettier-ignore
type Item = Of<typeof ITEM>;
export type Stored = Omit<Item, "secret" | "contract">;

const SCHEMA = `CREATE TABLE credentials (handle TEXT NOT NULL, generation INTEGER NOT NULL, sealed BLOB NOT NULL, PRIMARY KEY (handle, generation)) STRICT;`;
/** How long a replaced token may finish the changes that began with it. Nothing new starts with it. */
export const MAX_OVERLAP_SECONDS = 3600;

export class LocalVault implements Vault {
  readonly integration = "mock";
  readonly #db: DatabaseSync;
  readonly #key: Uint8Array;
  readonly #clock: () => number;

  constructor(path: string, key: Uint8Array, clock: () => number) {
    if (key.length !== 32) throw new Denied("credential_unavailable");
    this.#key = Uint8Array.from(key);
    this.#clock = clock;
    if (path !== ":memory:" && !existsSync(path)) closeSync(openSync(path, "wx", 0o600));
    this.#db = new DatabaseSync(path, { timeout: 10_000 });
    this.#db.exec("PRAGMA synchronous=FULL; PRAGMA secure_delete=ON;");
    this.#atomic(() => {
      if (this.#db.prepare("SELECT count(*) AS n FROM sqlite_master").get()?.n === 0) this.#db.exec(SCHEMA);
    });
  }
  close(): void {
    this.#db.close();
  }

  #atomic<T>(work: () => T): T {
    this.#db.exec("BEGIN IMMEDIATE");
    try {
      const out = work();
      this.#db.exec("COMMIT");
      return out;
    } catch (error) {
      this.#db.exec("ROLLBACK");
      throw error;
    }
  }
  static #place = (handle: string, generation: number): Buffer => Buffer.from(`gefi.cloudflare.stored-credential.v1\0${handle}\0${generation}`);
  #write(item: Item): void {
    const { handle, generation } = item.record;
    const iv = randomBytes(12);
    const cipher = createCipheriv("aes-256-gcm", this.#key, iv).setAAD(LocalVault.#place(handle, generation));
    const sealed = Buffer.concat([iv, cipher.update(canonical(ITEM(item)), "utf8"), cipher.final(), cipher.getAuthTag()]);
    this.#db.prepare("INSERT INTO credentials VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET sealed = excluded.sealed").run(handle, generation, sealed);
  }
  #items(handle: string): Item[] {
    return this.#db.prepare("SELECT generation, sealed FROM credentials WHERE handle = ? ORDER BY generation").all(handle).map((row) => {
      try {
        const sealed = Buffer.from(row.sealed as Uint8Array);
        const open = createDecipheriv("aes-256-gcm", this.#key, sealed.subarray(0, 12), { authTagLength: 16 }).setAAD(LocalVault.#place(handle, Number(row.generation))).setAuthTag(sealed.subarray(-16));
        return ITEM(strictParse(Buffer.concat([open.update(sealed.subarray(12, -16)), open.final()])));
      } catch {
        throw new Denied("integrity_failed");
      }
    });
  }
  #item(handle: string, generation: number): Item {
    const item = this.#items(handle).find((i) => i.record.generation === generation);
    if (!item) throw new Denied("credential_unavailable");
    return item;
  }

  handles(): string[] {
    return this.#db.prepare("SELECT DISTINCT handle FROM credentials ORDER BY handle").all().map((r) => String(r.handle));
  }
  /** Every generation without its secret. */
  list(handle: string): Stored[] {
    return this.#items(handle).map(({ secret: _, contract: __, ...rest }) => rest);
  }

  /** Put a new generation beside the current one. Nobody is given it until `activate`. */
  stage(record: Omit<CredentialRecord, "generation">, raw: string): CredentialRecord {
    return this.#atomic(() => {
      const known = this.#items(record.handle);
      if (known.some((i) => i.state === "staged")) throw new Denied("resource_busy");
      if (known.some((i) => i.secret === raw)) throw new Denied("credential_changed"); // The same secret is no rotation.
      const last = known.at(-1)?.record;
      if (last && (["type", "project", "environment", "role", "account"] as const).some((k) => last[k] !== record[k])) throw new Denied("credential_mismatch");
      const full: CredentialRecord = { ...record, generation: (last?.generation ?? 0) + 1 };
      let item: Item;
      try {
        item = ITEM({ contract: "gefi.cloudflare.stored-credential.v1", record: full, state: "staged", until: null, checked_at: null, revoked: "no", secret: raw });
      } catch {
        throw new Denied("credential_mismatch"); // Without the value: it could be a real secret.
      }
      this.#write(item);
      return item.record;
    });
  }
  /** The staged secret, for the check before `activate` and for nothing else. */
  openStaged(handle: string, generation: number): Secret {
    const item = this.#item(handle, generation);
    if (item.state !== "staged") throw new Denied("credential_changed");
    return new Secret(item.secret!);
  }
  checked(handle: string, generation: number): void {
    this.#atomic(() => {
      const item = this.#item(handle, generation);
      if (item.state === "withdrawn") throw new Denied("credential_revoked");
      this.#write({ ...item, checked_at: this.#clock() });
    });
  }
  /** Make a checked generation the current one. The one before ends after `overlap` seconds. */
  activate(handle: string, generation: number, overlap = 0): void {
    if (!Number.isSafeInteger(overlap) || overlap < 0 || overlap > MAX_OVERLAP_SECONDS) throw new Denied("credential_mismatch");
    this.#atomic(() => {
      const item = this.#item(handle, generation);
      if (item.state !== "staged") throw new Denied("credential_changed");
      if (item.checked_at === null) throw new Denied("permission_missing");
      for (const old of this.#items(handle).filter((i) => i.state === "current")) this.#write({ ...old, state: "retiring", until: this.#clock() + overlap });
      this.#write({ ...item, state: "current" });
    });
  }
  /** Erase this generation and all before it. The rows stay, so a number is never used again. */
  withdraw(handle: string, generation: number): number {
    return this.#atomic(() => this.#erase(this.#items(handle).filter((i) => i.record.generation <= generation)));
  }
  /** Erase one staged generation and nothing before it. */
  discard(handle: string, generation: number): number {
    return this.#atomic(() => this.#erase(this.#items(handle).filter((i) => i.record.generation === generation && i.state === "staged")));
  }
  #erase(items: readonly Item[]): number {
    const live = items.filter((i) => i.state !== "withdrawn");
    for (const i of live) this.#write({ ...i, state: "withdrawn", until: null, secret: null });
    return live.length;
  }
  /** Erase what has ended. */
  sweep(): number {
    const now = this.#clock();
    return this.#atomic(() => this.handles().reduce((n, h) => n + this.#erase(this.#items(h).filter((i) => (i.state === "retiring" && now >= i.until!) || now >= i.record.expires_at)), 0));
  }
  confirmRevoked(handle: string, generation: number): void {
    this.#atomic(() => {
      const item = this.#item(handle, generation);
      if (item.state !== "withdrawn") throw new Denied("credential_changed");
      this.#write({ ...item, revoked: "yes" });
    });
  }
  /** Erased here, but nobody confirmed that the provider refuses them. Somebody may still hold a copy. */
  unconfirmed(): { handle: string; generation: number }[] {
    return this.handles().flatMap((handle) => this.list(handle).filter((i) => i.state === "withdrawn" && i.revoked === "no").map((i) => ({ handle, generation: i.record.generation })));
  }

  async describe(handle: string): Promise<CredentialRecord | null> {
    return this.#items(handle).find((i) => i.state === "current")?.record ?? null;
  }
  async finishing(handle: string, generation: number): Promise<CredentialRecord | null> {
    return this.#items(handle).find((i) => i.record.generation === generation && i.state === "retiring" && this.#clock() < i.until!)?.record ?? null;
  }
  async open(handle: string, generation: number): Promise<Secret | null> {
    const item = this.#items(handle).find((i) => i.record.generation === generation);
    const usable = item?.state === "current" || (item?.state === "retiring" && this.#clock() < item.until!);
    return usable ? new Secret(item.secret!) : null;
  }
  async checkedAt(handle: string, generation: number): Promise<number | null> {
    return this.#items(handle).find((i) => i.record.generation === generation)?.checked_at ?? null;
  }
}
