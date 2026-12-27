/**
 * The canary ledger in one local file, for all processes of one machine. Import it from the package path
 * `./canary-store`, so that the connector itself needs no SQLite.
 *
 * A file that is missing, full, locked or damaged gives `dependency_failed`, and nothing is sent. Never delete or copy
 * back the file while its authorization is valid: that would give requests back.
 */
import { closeSync, constants, fstatSync, openSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { digest } from "../contracts/v1/canonical.ts";
import type { Json } from "../contracts/v1/canonical.ts";
import { ConnectorError, isReason } from "../contracts/v1/errors.ts";
import type { Reason } from "../contracts/v1/errors.ts";
import type { Integration } from "../contracts/v1/ports.ts";
import { REGISTRY_DIGEST } from "../registry/registry.ts";
import { spent } from "./canary.ts";
import type { CanaryKey, CanaryLedger, CanaryRequest, CanaryResult, CanaryUsage } from "./canary.ts";
import { CanaryConfig } from "./remote.ts";

const SCHEMA = `
CREATE TABLE IF NOT EXISTS canaries (ref TEXT PRIMARY KEY, config TEXT NOT NULL, registry TEXT NOT NULL, integration TEXT NOT NULL, request_limit INTEGER NOT NULL, starts_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL, stopped TEXT) STRICT;
CREATE TRIGGER IF NOT EXISTS canaries_fixed BEFORE UPDATE ON canaries WHEN OLD.stopped IS NOT NULL OR NEW.ref != OLD.ref OR NEW.config != OLD.config OR NEW.registry != OLD.registry OR NEW.integration != OLD.integration OR NEW.request_limit != OLD.request_limit OR NEW.starts_ms != OLD.starts_ms OR NEW.expires_ms != OLD.expires_ms BEGIN SELECT RAISE(ABORT, 'fixed'); END;
CREATE TRIGGER IF NOT EXISTS canaries_kept BEFORE DELETE ON canaries BEGIN SELECT RAISE(ABORT, 'kept'); END;
CREATE TABLE IF NOT EXISTS requests (ref TEXT NOT NULL REFERENCES canaries, reservation INTEGER NOT NULL, operation TEXT NOT NULL, at TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT 'unresolved', status INTEGER, bytes INTEGER NOT NULL DEFAULT 0, duration_ms INTEGER NOT NULL DEFAULT 0, response_digest TEXT, rate_remaining INTEGER, PRIMARY KEY (ref, reservation)) STRICT;
CREATE TRIGGER IF NOT EXISTS requests_settle_once BEFORE UPDATE ON requests WHEN OLD.outcome != 'unresolved' OR NEW.ref != OLD.ref OR NEW.reservation != OLD.reservation OR NEW.operation != OLD.operation OR NEW.at != OLD.at BEGIN SELECT RAISE(ABORT, 'final'); END;
CREATE TRIGGER IF NOT EXISTS requests_kept BEFORE DELETE ON requests BEGIN SELECT RAISE(ABORT, 'kept'); END;`;

/** Clocks of two processes may differ a little. A clock that goes back further could bring back an old authorization. */
const DRIFT_MS = 5000;

interface Row { config: string; registry: string; integration: string; request_limit: number; starts_ms: number; expires_ms: number; stopped: string | null }

export class SqliteCanaryLedger implements CanaryLedger {
  readonly durable: boolean;
  readonly #db: DatabaseSync;

  constructor(path: string) {
    this.durable = path !== "" && !path.startsWith(":memory:") && !path.includes("mode=memory");
    // Only the owner may read or write the file. SQLite gives its journal the same rights. An older file with wider
    // rights is refused and not repaired, because somebody else may have changed it already.
    this.#db = this.#guard(() => {
      if (this.durable) {
        const file = openSync(path, constants.O_RDWR | constants.O_CREAT | constants.O_NOFOLLOW, 0o600);
        try {
          if (process.platform !== "win32" && (fstatSync(file).mode & 0o077) !== 0) throw new ConnectorError("dependency_failed");
        } finally {
          closeSync(file);
        }
      }
      return new DatabaseSync(path, { timeout: 2000 });
    });
    this.#guard(() => this.#db.exec(`PRAGMA synchronous = FULL; PRAGMA foreign_keys = ON; ${SCHEMA}`));
  }

  close(): void {
    this.#db.close();
  }

  /**
   * Admits one authorization. `approved` is the host's own check with the authority that keeps the approvals: a
   * reference in a file proves nothing. The same document again changes nothing. Another one under the same reference is
   * refused, so nobody gets a new count by editing it.
   */
  open(raw: unknown, integration: Integration, approved: (authorization: NonNullable<CanaryConfig["authorization"]>, configDigest: string) => boolean): void {
    const parsed = CanaryConfig.safeParse(raw);
    if (!parsed.success || !parsed.data.enabled || !parsed.data.authorization) throw new ConnectorError("approval_required");
    const { authorization, limits } = parsed.data;
    const config = digest(parsed.data as unknown as Json);
    if (approved(authorization, config) !== true) throw new ConnectorError("approval_required");
    const key: CanaryKey = { ref: authorization.ref, config, registry: REGISTRY_DIGEST, integration };
    this.#transaction(() => {
      if (this.#db.prepare("SELECT 1 FROM canaries WHERE ref = ?").get(key.ref)) return void this.#row(key);
      this.#db.prepare("INSERT INTO canaries VALUES (?, ?, ?, ?, ?, ?, ?, NULL)")
        .run(key.ref, config, key.registry, integration, limits.requests, Date.parse(authorization.starts_at), Date.parse(authorization.expires_at));
    });
  }

  usage(key: CanaryKey): CanaryUsage {
    return this.#transaction(() => this.#usage(key, this.#row(key)));
  }

  reserve(key: CanaryKey, limit: number, operation: string, at: string): number {
    return this.#transaction(() => {
      const row = this.#row(key);
      const usage = this.#usage(key, row);
      const now = Date.parse(at);
      const last = Math.max(0, ...usage.requests.map((each) => Date.parse(each.at)));
      if (!(now >= row.starts_ms && now < row.expires_ms)) throw new ConnectorError("remote_disabled");
      if (now < last - DRIFT_MS) throw new ConnectorError("dependency_failed");
      const reason = spent(usage, Math.min(limit, row.request_limit), operation);
      if (reason) throw new ConnectorError(reason);
      const reservation = usage.requests.length + 1;
      this.#db.prepare("INSERT INTO requests (ref, reservation, operation, at) VALUES (?, ?, ?, ?)").run(key.ref, reservation, operation, at);
      return reservation;
    });
  }

  settle(key: CanaryKey, reservation: number, result: CanaryResult): void {
    this.#transaction(() => {
      this.#row(key);
      const { changes } = this.#db
        .prepare("UPDATE requests SET outcome = ?, status = ?, bytes = ?, duration_ms = ?, response_digest = ?, rate_remaining = ? WHERE ref = ? AND reservation = ?")
        .run(result.outcome, result.status, result.bytes, Math.round(result.duration_ms), result.response_digest, result.rate_remaining, key.ref, reservation);
      if (Number(changes) !== 1) throw new ConnectorError("dependency_failed");
    });
  }

  stop(key: CanaryKey, reason: Reason): void {
    this.#transaction(() => {
      if (this.#row(key).stopped === null) this.#db.prepare("UPDATE canaries SET stopped = ? WHERE ref = ?").run(reason, key.ref);
    });
  }

  /** For a person who ends a canary early. It needs the reference only and works for every version of the document. */
  revoke(ref: string): void {
    this.#transaction(() => this.#db.prepare("UPDATE canaries SET stopped = 'scope_revoked' WHERE ref = ? AND stopped IS NULL").run(ref));
  }

  #row(key: CanaryKey): Row {
    const row = this.#db.prepare("SELECT * FROM canaries WHERE ref = ?").get(key.ref) as unknown as Row | undefined;
    if (!row) throw new ConnectorError("approval_required");
    if (row.config !== key.config || row.registry !== key.registry || row.integration !== key.integration) throw new ConnectorError("approval_mismatch");
    return row;
  }

  #usage(key: CanaryKey, { stopped }: Row): CanaryUsage {
    const requests = this.#db
      .prepare("SELECT reservation, operation, at, outcome, status, bytes, duration_ms, response_digest, rate_remaining FROM requests WHERE ref = ? ORDER BY reservation")
      .all(key.ref).map((each) => ({ ...each })) as unknown as CanaryRequest[];
    // A gap means that somebody changed the file. The count can then no longer be trusted.
    if (requests.some((each, index) => each.reservation !== index + 1)) throw new ConnectorError("dependency_failed");
    return { requests, stopped: stopped === null ? null : isReason(stopped) ? stopped : "scope_revoked" };
  }

  #transaction<T>(work: () => T): T {
    return this.#guard(() => {
      this.#db.exec("BEGIN IMMEDIATE");
      try {
        const value = work();
        this.#db.exec("COMMIT");
        return value;
      } catch (error) {
        if (this.#db.isTransaction) this.#db.exec("ROLLBACK");
        throw error;
      }
    });
  }

  /** The message of SQLite may name the path, so it is not passed on. */
  #guard<T>(work: () => T): T {
    try {
      return work();
    } catch (error) {
      throw error instanceof ConnectorError ? error : new ConnectorError("dependency_failed");
    }
  }
}
