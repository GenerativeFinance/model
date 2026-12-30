/**
 * Choosing and checking one credential for one operation.
 *
 * A valid token is not enough. The record must name this project, environment, role, account and zone. The permission
 * used is the intersection of what the record lists, what the role may ever hold and what the operation needs. There
 * is no fallback to another handle, an environment variable or a global key.
 */
import { ceiling, roleFor, type Rule } from "../policy/operations.ts";
import { Denied } from "../policy/reasons.ts";
import type { Profile } from "./profile.ts";
import type { CredentialRecord, Secret, Vault } from "./vault.ts";

export interface TokenStatus {
  readonly status: "active" | "disabled" | "expired" | "unknown";
  readonly expires_at: number | null;
}
/** Asks the provider whether one token is active, with the endpoint for its type. It proves nothing about scope. */
export interface TokenVerifier {
  verify(type: CredentialRecord["type"], secret: Secret): Promise<TokenStatus>;
}
/** Withdrawn generations. The ledger implements it, so a withdrawal survives a restart. */
export interface CredentialRegister {
  lowestUsable(handle: string): number;
}

/** When the permissions of a generation were last compared with the provider's own answer. */
export interface GrantChecks {
  checkedAt(handle: string, generation: number): Promise<number | null>;
}

export interface Lease {
  readonly handle: string;
  readonly generation: number;
  readonly permission: string;
  readonly secret: Secret;
}

const VERIFIED_FOR_SECONDS = 60;
export const GRANT_CHECK_SECONDS = 86_400;

export function activeToken(answer: TokenStatus | null | undefined, now: number): boolean {
  return answer?.status === "active" && (answer.expires_at === null || (Number.isSafeInteger(answer.expires_at) && answer.expires_at > now));
}

export function effectivePermissions(record: CredentialRecord, profile: Profile): ReadonlySet<string> {
  const allowed = ceiling(record.role, profile.environment);
  return new Set(record.permissions.filter((p) => allowed.has(p)));
}

export class Credentials {
  readonly #vault: Vault;
  readonly #verifier: TokenVerifier;
  readonly #register: CredentialRegister;
  readonly #clock: () => number;
  readonly #grants: GrantChecks | null;
  readonly #verified = new Map<string, number>();
  readonly #checking = new Map<string, { started: number; pending: Promise<{ answer: TokenStatus; started: number }> }>();
  #epoch = 0;

  #checkRecord(record: CredentialRecord, now: number): void {
    if (!Number.isSafeInteger(record.generation) || record.generation < 1) throw new Denied("credential_mismatch");
    if (record.generation < this.#register.lowestUsable(record.handle)) throw new Denied("credential_revoked");
    if (!Number.isSafeInteger(record.not_before) || !Number.isSafeInteger(record.expires_at) || now < record.not_before || now >= record.expires_at) {
      throw new Denied("credential_inactive");
    }
  }

  constructor(vault: Vault, verifier: TokenVerifier, register: CredentialRegister, clock: () => number, grants: GrantChecks | null = null) {
    this.#grants = grants;
    this.#vault = vault;
    this.#verifier = verifier;
    this.#register = register;
    this.#clock = clock;
  }

  /**
   * The record that this operation would use, after every check that needs no secret and no provider. `began` is the
   * generation that a running change used for its first request. It keeps that one while the vault lets it finish.
   */
  async select(profile: Profile, rule: Rule, zone: string | null, began?: number): Promise<CredentialRecord> {
    return (await this.#select(profile, rule, zone, began)).record;
  }

  async #select(profile: Profile, rule: Rule, zone: string | null, began?: number): Promise<{ record: CredentialRecord; grantUntil: number }> {
    const role = roleFor(rule, profile.environment);
    const handle = profile.vault.find((v) => v.role === role)?.handle;
    if (!handle) throw new Denied("credential_unavailable");
    let r: CredentialRecord | null;
    try {
      r = await this.#vault.describe(handle);
      if (began !== undefined && r?.generation !== began) r = (await this.#vault.finishing?.(handle, began)) ?? r;
    } catch {
      throw new Denied("credential_unavailable");
    }
    if (!r) throw new Denied("credential_unavailable");
    if (
      r.handle !== handle || r.project !== profile.project || r.environment !== profile.environment || r.role !== role ||
      r.account !== profile.account.id || (r.type !== "account_token" && r.type !== "user_token") ||
      !r.zones.every((z) => profile.zones.some((mine) => mine.id === z)) || (rule.scope === "zone" && (zone === null || !r.zones.includes(zone)))
    )
      throw new Denied("credential_mismatch");
    this.#checkRecord(r, this.#clock());
    const allowed = ceiling(role, profile.environment);
    if (r.permissions.some((p) => !allowed.has(p))) throw new Denied("permission_excessive");
    if (!effectivePermissions(r, profile).has(rule.permission)) throw new Denied("permission_missing");
    if (this.#grants) {
      const at = await this.#grants.checkedAt(handle, r.generation).catch(() => null);
      const now = this.#clock();
      if (at === null || !Number.isSafeInteger(at) || at > now || now - at >= GRANT_CHECK_SECONDS) throw new Denied("permission_missing");
      this.#checkRecord(r, now);
      return { record: r, grantUntil: at + GRANT_CHECK_SECONDS };
    }
    return { record: r, grantUntil: Infinity };
  }

  #verification(key: string, record: CredentialRecord, secret: Secret, started: number, epoch: number): Promise<{ answer: TokenStatus; started: number }> {
    const current = this.#checking.get(key);
    if (current && started >= current.started && started - current.started < VERIFIED_FOR_SECONDS) return current.pending;
    const pending = Promise.resolve().then(async () => {
      if (epoch !== this.#epoch) throw new Denied("credential_changed");
      try {
        return { answer: await this.#verifier.verify(record.type, secret), started };
      } catch {
        throw new Denied("credential_unavailable");
      }
    }).finally(() => {
      if (this.#checking.get(key)?.pending === pending) this.#checking.delete(key);
    });
    this.#checking.set(key, { started, pending });
    return pending;
  }

  #checkLease(record: CredentialRecord, now: number, grantUntil: number, epoch: number): void {
    this.#checkRecord(record, now);
    if (epoch !== this.#epoch) throw new Denied("credential_changed");
    if (now >= grantUntil) throw new Denied("permission_missing");
  }

  /** Open the secret and make sure that the provider still accepts it. A change never moves to another generation half way. The caller must destroy the lease's secret. */
  async lease(profile: Profile, rule: Rule, zone: string | null, expected?: number): Promise<Lease> {
    const epoch = this.#epoch;
    const { record, grantUntil } = await this.#select(profile, rule, zone, expected);
    if (epoch !== this.#epoch || (expected !== undefined && record.generation !== expected)) throw new Denied("credential_changed");
    let secret: Secret | null;
    try {
      secret = await this.#vault.open(record.handle, record.generation);
    } catch {
      throw new Denied("credential_unavailable");
    }
    if (!secret) throw new Denied("credential_changed");
    try {
      const key = `${record.handle}#${record.generation}`;
      const now = this.#clock();
      this.#checkLease(record, now, grantUntil, epoch);
      if (now >= (this.#verified.get(key) ?? 0)) {
        const { answer, started } = await this.#verification(key, record, secret, now, epoch);
        const received = this.#clock();
        this.#checkLease(record, received, grantUntil, epoch);
        if (received < started || received - started >= VERIFIED_FOR_SECONDS) throw new Denied("credential_unavailable");
        if (!activeToken(answer, received)) throw new Denied("credential_inactive");
        this.#verified.set(key, Math.min(started + VERIFIED_FOR_SECONDS, record.expires_at, answer.expires_at ?? Infinity));
      }
      return { handle: record.handle, generation: record.generation, permission: rule.permission, secret };
    } catch (error) {
      secret.destroy();
      throw error;
    }
  }

  /** Forget every verification, for example after a halt or a withdrawal. */
  forget(): void {
    this.#epoch += 1;
    this.#verified.clear();
    this.#checking.clear();
  }
}
