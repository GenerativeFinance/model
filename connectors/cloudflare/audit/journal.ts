/**
 * One append-only hash chain per project, plus one for the host.
 *
 * Each event holds the digest of the one before it, as in the model repository's audit ledger (PR 86). A chain shows
 * changes, gaps and reordering. It cannot show that its newest events were cut off, so note its head somewhere else.
 */
import type { DatabaseSync } from "node:sqlite";
import { canonical, digest, type Json, sha256 } from "../policy/canonical.ts";
import { Denied, type Reason } from "../policy/reasons.ts";

export const HOST = "_host";
export const AUDIT_CONTRACT = "gefi.cloudflare.audit-event.v1";

export const JOURNAL_SCHEMA = `
CREATE TABLE audit (chain TEXT NOT NULL, seq INTEGER NOT NULL, digest TEXT NOT NULL UNIQUE, body TEXT NOT NULL, PRIMARY KEY (chain, seq)) STRICT;
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TABLE evidence (chain TEXT NOT NULL, digest TEXT NOT NULL, body TEXT, expires_at INTEGER NOT NULL, PRIMARY KEY (chain, digest)) STRICT;
`;

export interface AuditEvent {
  readonly event: string;
  readonly outcome: "allowed" | "denied" | "succeeded" | "failed" | "unknown" | "cancelled" | "withheld";
  readonly reason: Reason | null;
  readonly environment: string | null;
  readonly actor: string | null;
  readonly task: string | null;
  readonly operation: string | null;
  readonly target: string | null;
  readonly attempt: string | null;
  readonly profile_digest: string | null;
  readonly plan_digest: string | null;
  readonly approval_id: string | null;
  readonly reviewer: string | null;
  readonly request_digest: string | null;
  readonly response_digest: string | null;
  readonly credential_generation: number | null;
  readonly provider_status: number | null;
  readonly cost_microusd: number | null;
  /** The connector's own audit record of model#61, kept as evidence until it expires. */
  readonly record_digest: string | null;
}
export const BLANK: Omit<AuditEvent, "event" | "outcome"> = Object.freeze({
  reason: null, environment: null, actor: null, task: null, operation: null, target: null, attempt: null,
  profile_digest: null, plan_digest: null, approval_id: null, reviewer: null, request_digest: null,
  response_digest: null, credential_generation: null, provider_status: null, cost_microusd: null, record_digest: null,
}); // prettier-ignore

export type StoredEvent = AuditEvent & { readonly contract: string; readonly chain: string; readonly seq: number; readonly previous: string | null; readonly at: number; readonly epoch: number };

export class Journal {
  readonly #db: DatabaseSync;
  constructor(db: DatabaseSync) {
    this.#db = db;
  }

  head(chain: string): { seq: number; digest: string } | null {
    const row = this.#db.prepare("SELECT seq, digest FROM audit WHERE chain = ? ORDER BY seq DESC LIMIT 1").get(chain);
    return row ? { seq: Number(row.seq), digest: String(row.digest) } : null;
  }

  /** Must run inside the transaction of the decision it records. */
  append(chain: string, at: number, epoch: number, event: AuditEvent): string {
    const last = this.head(chain);
    const body = { contract: AUDIT_CONTRACT, chain, seq: (last?.seq ?? 0) + 1, previous: last?.digest ?? null, at, epoch, ...event };
    const id = digest(body);
    this.#db.prepare("INSERT INTO audit VALUES (?, ?, ?, ?)").run(chain, body.seq, id, canonical(body));
    return id;
  }

  chains(): string[] {
    return this.#db.prepare("SELECT DISTINCT chain FROM audit ORDER BY chain").all().map((r) => String(r.chain));
  }

  /** The events of one chain, or only those behind the number `after`. */
  events(chain: string, after = 0): StoredEvent[] {
    return this.#db.prepare("SELECT body FROM audit WHERE chain = ? AND seq > ? ORDER BY seq").all(chain, after).map((r) => JSON.parse(String(r.body)) as StoredEvent);
  }

  /** Recompute one chain. With `noted`, a head that was recorded elsewhere, a cut tail is found as well. */
  verify(chain: string, noted?: string): string | null {
    let previous: string | null = null;
    let seq = 0;
    let seen = noted === undefined;
    for (const row of this.#db.prepare("SELECT seq, digest, body FROM audit WHERE chain = ? ORDER BY seq").iterate(chain)) {
      let body: StoredEvent;
      try {
        body = JSON.parse(String(row.body)) as StoredEvent;
      } catch {
        throw new Denied("integrity_failed");
      }
      seq++;
      if (sha256(String(row.body)) !== row.digest || body.seq !== seq || Number(row.seq) !== seq || body.previous !== previous || body.chain !== chain)
        throw new Denied("integrity_failed");
      previous = String(row.digest);
      seen ||= previous === noted;
    }
    if (!seen) throw new Denied("integrity_failed");
    return previous;
  }

  /** Keep a redacted body until it expires. The chain keeps its digest for good. */
  keep(chain: string, body: Json, expiresAt: number): string {
    const id = digest(body);
    this.#db
      .prepare("INSERT INTO evidence VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET body = excluded.body, expires_at = max(expires_at, excluded.expires_at)")
      .run(chain, id, canonical(body), expiresAt);
    return id;
  }

  evidence(chain: string, id: string, now: number): { state: "present"; body: Json } | { state: "expired" | "unknown" } {
    const row = this.#db.prepare("SELECT body, expires_at FROM evidence WHERE chain = ? AND digest = ?").get(chain, id);
    if (!row) return { state: "unknown" };
    if (row.body === null || now >= Number(row.expires_at)) return { state: "expired" };
    if (sha256(String(row.body)) !== id) throw new Denied("integrity_failed");
    return { state: "present", body: JSON.parse(String(row.body)) as Json };
  }

  purge(now: number): number {
    return Number(this.#db.prepare("UPDATE evidence SET body = NULL WHERE body IS NOT NULL AND expires_at <= ?").run(now).changes);
  }
}
