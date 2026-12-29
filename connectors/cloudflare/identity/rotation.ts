/**
 * The life of a credential: checked against the provider before anyone is given it, replaced before it ends, and
 * withdrawn here first and at the provider second.
 *
 * What a token may do is read from the provider and compared with what the administrator recorded. That a token is
 * active says nothing about this. An answer that is missing or incomplete lets no new token in, and erases none.
 */
import { ceiling } from "../policy/operations.ts";
import { Denied } from "../policy/reasons.ts";
import type { OperatorActions } from "../audit/register.ts";
import { activeToken } from "./credentials.ts";
import type { Credentials, TokenVerifier } from "./credentials.ts";
import type { LocalVault } from "./store.ts";
import type { CredentialRecord, Secret } from "./vault.ts";

/** What the provider says about one token. */
export interface Discovery {
  /** False when the provider showed only part of it, for example when the asking token may not read all policies. */
  readonly complete: boolean;
  readonly account: string;
  /** Zones that it reaches, or null for all zones of the account. */
  readonly zones: readonly string[] | null;
  readonly permissions: readonly string[];
  readonly expires_at: number | null;
}
/** The administrative side of the provider. Only a synthetic one exists. */
export interface TokenAdmin {
  discover(record: CredentialRecord, secret: Secret): Promise<Discovery | null>;
  /** True only when the provider itself said that the token is gone. */
  revoke(record: CredentialRecord): Promise<boolean>;
}

/** Compare the record with the provider's answer. Both more and less than recorded is refused. */
export function compareGrant(record: CredentialRecord, found: Discovery | null): number {
  // What a part of the answer shows is true. What it does not show is unknown, and that says nothing about the token.
  if (!found) throw new Denied("credential_unavailable");
  if (found.account !== record.account || found.zones?.some((z) => !record.zones.includes(z))) throw new Denied("credential_mismatch");
  const allowed = ceiling(record.role, record.environment);
  if (found.permissions.some((p) => !record.permissions.includes(p) || !allowed.has(p))) throw new Denied("permission_excessive");
  if (!found.complete) throw new Denied("credential_unavailable");
  // A token that lives longer than its record would still work after the policy has forgotten it.
  const { zones } = found;
  const expiry = found.expires_at;
  if (zones === null || expiry === null || !Number.isSafeInteger(expiry) || expiry > record.expires_at) throw new Denied("credential_mismatch");
  if (record.permissions.some((p) => !found.permissions.includes(p)) || record.zones.some((z) => !zones.includes(z))) throw new Denied("permission_missing");
  return expiry;
}

/** Longer than any attempt may last: `deadline_ms` in `policy/documents.ts` ends at 30 seconds. */
export const ROTATION_OVERLAP_SECONDS = 60;

export interface LifecycleParts {
  readonly vault: LocalVault;
  readonly verifier: TokenVerifier;
  readonly admin: TokenAdmin;
  readonly operator: OperatorActions;
  readonly credentials: Credentials;
  readonly clock: () => number;
}
export class Lifecycle {
  readonly #p: LifecycleParts;
  constructor(parts: LifecycleParts) {
    this.#p = parts;
  }

  async #inspect(record: CredentialRecord, secret: Secret): Promise<void> {
    let status;
    let found;
    try {
      status = await this.#p.verifier.verify(record.type, secret);
      found = await this.#p.admin.discover(record, secret);
    } catch {
      throw new Denied("credential_unavailable");
    }
    const now = this.#p.clock();
    if (!activeToken(status, now) || now < record.not_before || now >= record.expires_at) throw new Denied("credential_inactive");
    if (compareGrant(record, found) <= now) throw new Denied("credential_inactive");
  }

  /** Take in a new credential, or the next generation of one. It becomes current only when every check passes. */
  async admit(record: Omit<CredentialRecord, "generation">, raw: string, overlap = 0): Promise<CredentialRecord> {
    const { vault } = this.#p;
    const staged = vault.stage(record, raw);
    const secret = vault.openStaged(staged.handle, staged.generation);
    try {
      await this.#inspect(staged, secret);
      vault.checked(staged.handle, staged.generation);
      vault.activate(staged.handle, staged.generation, overlap);
      return staged;
    } catch (error) {
      this.#discard(staged);
      throw error;
    } finally {
      secret.destroy();
    }
  }
  /**
   * Replace the current credential while changes may be running. A change that began with the old one finishes with it,
   * and everything that is admitted from now on gets the new one. No attempt lives longer than the overlap, so there is
   * no need to know what is running, and nothing can slip in between a look and the change. A withdrawal ends the old
   * one at once, whatever is running.
   */
  rotate(record: Omit<CredentialRecord, "generation">, raw: string): Promise<CredentialRecord> {
    return this.admit(record, raw, ROTATION_OVERLAP_SECONDS);
  }
  /** Only the staged generation. The current one keeps working when its successor is refused. */
  #discard({ handle, generation }: CredentialRecord): void {
    this.#p.vault.discard(handle, generation);
  }
  /** After a crash: a generation that was staged and never became current is not used. Returns how many there were. */
  recover(): number {
    const { vault } = this.#p;
    const left = vault.handles().flatMap((h) => vault.list(h).filter((i) => i.state === "staged").map((i) => i.record));
    left.forEach((r) => this.#discard(r));
    return left.length + vault.sweep();
  }

  /** Compare every current credential with the provider again. One that no longer matches is erased at once. */
  async recheck(): Promise<{ handle: string; generation: number; reason: string }[]> {
    const { vault, credentials } = this.#p;
    const out: { handle: string; generation: number; reason: string }[] = [];
    for (const handle of vault.handles()) {
      const record = await vault.describe(handle);
      const secret = record && (await vault.open(handle, record.generation));
      if (!record || !secret) continue;
      try {
        await this.#inspect(record, secret);
        vault.checked(handle, record.generation);
      } catch (error) {
        const reason = error instanceof Denied ? error.code : "internal";
        out.push({ handle, generation: record.generation, reason });
        // An unreachable provider, or a part of an answer, proves nothing. The last check then ages, and `Credentials` stops using it.
        if (reason !== "credential_unavailable" && reason !== "internal") {
          vault.withdraw(handle, record.generation);
          credentials.forget();
        }
      } finally {
        secret.destroy();
      }
    }
    return out;
  }

  /** Handles whose current credential ends within `seconds`, or that have none. */
  due(seconds: number): string[] {
    const { vault, clock } = this.#p;
    return vault.handles().filter((h) => !vault.list(h).some((i) => i.state === "current" && i.record.expires_at > clock() + seconds));
  }

  /**
   * Withdraw a generation and all before it, with an operator's signature. The ledger refuses it from the first step
   * on. A provider that does not answer changes nothing about that, and `unconfirmed` keeps naming the token.
   */
  async revoke(envelope: Parameters<OperatorActions["withdraw"]>[0]): Promise<{ readonly register_head: string; readonly unconfirmed: readonly { handle: string; generation: number }[] }> {
    const { vault, operator, credentials } = this.#p;
    const { node, identity } = envelope.body as { node?: unknown; identity?: unknown };
    const parts = typeof identity === "string" ? /^(.+)#(\d{1,9})$/.exec(identity) : null;
    if (node !== "credential" || !parts) throw new Denied("document_malformed");
    const register_head = operator.withdraw(envelope);
    credentials.forget();
    vault.withdraw(parts[1]!, Number(parts[2]));
    return { register_head, unconfirmed: await this.confirm() };
  }
  /** Ask the provider to end every token that was erased here. Returns those that it did not confirm. */
  async confirm(): Promise<{ handle: string; generation: number }[]> {
    const { vault, admin } = this.#p;
    for (const { handle, generation } of vault.unconfirmed()) {
      const { record } = vault.list(handle).find((i) => i.record.generation === generation)!;
      if (await admin.revoke(record).catch(() => false)) vault.confirmRevoked(handle, generation);
    }
    return vault.unconfirmed();
  }
}
