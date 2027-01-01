/**
 * The canary ledger in one local file, for all processes of one machine. Import it from the package path
 * `./canary-store`, so that the connector itself needs no SQLite.
 *
 * A file that is missing, full, locked or damaged gives `dependency_failed`, and nothing is sent. Every row carries a
 * checksum, the number of requests is kept twice, and SQLite checks its own structure before each reservation, because a
 * damaged index can hide a request that was counted. This finds damage and not a deliberate edit: whoever may write the
 * file can also write the checksums. Never delete or copy back the file while its authorization is valid. That would give
 * requests back, and no check inside the file can notice it.
 */
import { hash } from "node:crypto";
import { closeSync, constants, lstatSync, openSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { digest } from "../contracts/v1/canonical.ts";
import type { Json } from "../contracts/v1/canonical.ts";
import { ConnectorError, isReason } from "../contracts/v1/errors.ts";
import type { Reason } from "../contracts/v1/errors.ts";
import type { Integration } from "../contracts/v1/ports.ts";
import { REGISTRY_DIGEST } from "../registry/registry.ts";
import { refusalFor, UNRESOLVED } from "./canary.ts";
import type { CanaryKey, CanaryLedger, CanaryRequest, CanaryResult, CanaryUsage } from "./canary.ts";
import { CanaryConfig } from "./remote.ts";

const SCHEMA = `
CREATE TABLE IF NOT EXISTS canaries (ref TEXT PRIMARY KEY, config TEXT NOT NULL, registry TEXT NOT NULL, integration TEXT NOT NULL, request_limit INTEGER NOT NULL, starts_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL, stopped TEXT, used INTEGER NOT NULL, checksum TEXT NOT NULL) STRICT;
CREATE TRIGGER IF NOT EXISTS canaries_fixed BEFORE UPDATE ON canaries WHEN OLD.stopped IS NOT NULL OR NEW.ref != OLD.ref OR NEW.config != OLD.config OR NEW.registry != OLD.registry OR NEW.integration != OLD.integration OR NEW.request_limit != OLD.request_limit OR NEW.starts_ms != OLD.starts_ms OR NEW.expires_ms != OLD.expires_ms OR NEW.used NOT IN (OLD.used, OLD.used + 1) BEGIN SELECT RAISE(ABORT, 'fixed'); END;
CREATE TRIGGER IF NOT EXISTS canaries_kept BEFORE DELETE ON canaries BEGIN SELECT RAISE(ABORT, 'kept'); END;
CREATE TABLE IF NOT EXISTS requests (ref TEXT NOT NULL REFERENCES canaries, reservation INTEGER NOT NULL, operation TEXT NOT NULL, at TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT 'unresolved', status INTEGER, bytes INTEGER NOT NULL DEFAULT 0, duration_ms INTEGER NOT NULL DEFAULT 0, response_digest TEXT, rate_remaining INTEGER, checksum TEXT NOT NULL, PRIMARY KEY (ref, reservation)) STRICT;
CREATE TRIGGER IF NOT EXISTS requests_settle_once BEFORE UPDATE ON requests WHEN OLD.outcome != 'unresolved' OR NEW.ref != OLD.ref OR NEW.reservation != OLD.reservation OR NEW.operation != OLD.operation OR NEW.at != OLD.at BEGIN SELECT RAISE(ABORT, 'final'); END;
CREATE TRIGGER IF NOT EXISTS requests_kept BEFORE DELETE ON requests BEGIN SELECT RAISE(ABORT, 'kept'); END;`;

/** Clocks of two processes may differ a little. A clock that goes back further could bring back an old authorization. */
const DRIFT_MS = 5000;

interface Row { ref: string; config: string; registry: string; integration: string; request_limit: number; starts_ms: number; expires_ms: number; stopped: string | null; used: number }
/** Over the names as well, so that a value cannot move to another column. */
const checksum = (values: object): string => hash("sha256", JSON.stringify(Object.entries(values).sort(([a], [b]) => (a < b ? -1 : 1))));
function intact<T extends object>(stored: Record<string, unknown>): T {
  const { checksum: found, ...values } = stored;
  if (found !== checksum(values)) throw new ConnectorError("dependency_failed");
  return values as T;
}

type StoredRequest = CanaryRequest & { ref: string; checksum: string };
const REQUEST_FIELDS = ["at", "bytes", "duration_ms", "operation", "outcome", "rate_remaining",
  "ref", "reservation", "response_digest", "status"] as const;

/** The original sorted-entry format, with the order fixed for the frequently checked request rows. */
const requestChecksum = (row: Omit<StoredRequest, "checksum">): string =>
  hash("sha256", JSON.stringify(REQUEST_FIELDS.map((name) => [name, row[name]])));
const stopReason = (stopped: string | null): Reason | null =>
  stopped === null ? null : isReason(stopped) ? stopped : "scope_revoked";

function privateFile(path: string) {
  const held = lstatSync(path, { throwIfNoEntry: false });
  if (!held) return undefined;
  if (!held.isFile() || held.nlink !== 1 || (process.geteuid && (held.uid !== process.geteuid() || (held.mode & 0o077) !== 0))) {
    throw new ConnectorError("dependency_failed");
  }
  return held;
}

export class SqliteCanaryLedger implements CanaryLedger {
  readonly durable: boolean;
  readonly #db: DatabaseSync;

  constructor(path: string) {
    this.durable = path !== "" && !path.startsWith(":memory:") && !path.includes("mode=memory");
    // Only the owner may read or write the file. SQLite gives its journal the same rights. An older file with wider
    // rights is refused and not repaired, because somebody else may have changed it already.
    this.#db = this.#guard(() => {
      if (this.durable && !privateFile(path)) {
        try {
          closeSync(openSync(path, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW, 0o600));
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
        }
      }
      const before = this.durable ? privateFile(path) : undefined;
      if (this.durable && !before) throw new ConnectorError("dependency_failed");
      const db = new DatabaseSync(path, { timeout: 2000 });
      try {
        const after = this.durable ? privateFile(path) : undefined;
        if (before && (before.dev !== after?.dev || before.ino !== after.ino)) throw new ConnectorError("dependency_failed");
        db.exec(`PRAGMA synchronous = FULL; PRAGMA foreign_keys = ON; ${SCHEMA}`);
        return db;
      } catch (error) {
        db.close();
        throw error;
      }
    });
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
      const row: Row = {
        ref: key.ref, config, registry: key.registry, integration, request_limit: limits.requests,
        starts_ms: Date.parse(authorization.starts_at), expires_ms: Date.parse(authorization.expires_at), stopped: null, used: 0,
      };
      this.#db.prepare("INSERT INTO canaries VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 0, ?)")
        .run(row.ref, row.config, row.registry, row.integration, row.request_limit, row.starts_ms, row.expires_ms, checksum(row));
    });
  }

  usage(key: CanaryKey): CanaryUsage {
    return this.#transaction(() => {
      const row = this.#row(key);
      const requests = Array.from(this.#history(row), ({ ref: _, checksum: _checksum, ...request }) => request);
      return { requests, stopped: stopReason(row.stopped) };
    }, "BEGIN");
  }

  refusal(key: CanaryKey, limit: number, operation: string): Reason | null {
    return this.#transaction(() => this.#admission(this.#row(key), limit, operation), "BEGIN");
  }

  reserve(key: CanaryKey, limit: number, operation: string, at: string): number {
    const result = this.#transaction(() => {
      const [health] = this.#db.prepare("PRAGMA integrity_check(1)").all();
      if (health?.["integrity_check"] !== "ok") throw new ConnectorError("dependency_failed");
      const row = this.#row(key);
      const now = Date.parse(at);
      if (now >= row.expires_ms) {
        if (row.stopped === null) this.#update({ ...row, stopped: "remote_disabled" });
        return null;
      }
      if (!(now >= row.starts_ms)) throw new ConnectorError("remote_disabled");
      const reason = this.#admission(row, limit, operation, now);
      if (reason) throw new ConnectorError(reason);
      const reservation = row.used + 1;
      const made = { ref: key.ref, reservation, operation, at, ...UNRESOLVED };
      this.#db.prepare("INSERT INTO requests (ref, reservation, operation, at, checksum) VALUES (?, ?, ?, ?, ?)").run(key.ref, reservation, operation, at, requestChecksum(made));
      this.#update({ ...row, used: reservation });
      return reservation;
    });
    if (result === null) throw new ConnectorError("remote_disabled");
    return result;
  }

  settle(key: CanaryKey, reservation: number, result: CanaryResult): void {
    this.#transaction(() => {
      this.#row(key);
      const stored = this.#db.prepare("SELECT * FROM requests WHERE ref = ? AND reservation = ?").get(key.ref, reservation);
      if (!stored) throw new ConnectorError("dependency_failed");
      const { outcome, status, bytes, response_digest, rate_remaining } = result;
      const end = { outcome, status, bytes, duration_ms: Math.round(result.duration_ms), response_digest, rate_remaining };
      const { changes } = this.#db
        .prepare("UPDATE requests SET outcome = ?, status = ?, bytes = ?, duration_ms = ?, response_digest = ?, rate_remaining = ?, checksum = ? WHERE ref = ? AND reservation = ?")
        .run(end.outcome, end.status, end.bytes, end.duration_ms, end.response_digest, end.rate_remaining, checksum({ ...intact(stored), ...end }), key.ref, reservation);
      if (Number(changes) !== 1) throw new ConnectorError("dependency_failed");
    });
  }

  stop(key: CanaryKey, reason: Reason): void {
    this.#transaction(() => {
      const row = this.#row(key);
      if (row.stopped === null) this.#update({ ...row, stopped: reason });
    });
  }

  /** For a person who ends a canary early. It needs the reference only and works for every version of the document. */
  revoke(ref: string): void {
    this.#transaction(() => {
      const stored = this.#db.prepare("SELECT * FROM canaries WHERE ref = ? AND stopped IS NULL").get(ref);
      if (stored) this.#update({ ...intact<Row>(stored), stopped: "scope_revoked" });
    });
  }

  #update(row: Row): void {
    this.#db.prepare("UPDATE canaries SET stopped = ?, used = ?, checksum = ? WHERE ref = ?").run(row.stopped, row.used, checksum(row), row.ref);
  }

  #row(key: CanaryKey): Row {
    const stored = this.#db.prepare("SELECT * FROM canaries WHERE ref = ?").get(key.ref);
    if (!stored) throw new ConnectorError("approval_required");
    const row = intact<Row>(stored);
    if (row.config !== key.config || row.registry !== key.registry || row.integration !== key.integration) throw new ConnectorError("approval_mismatch");
    return row;
  }

  #admission(row: Row, limit: number, operation: string, now?: number): Reason | null {
    let forbidden = false;
    for (const request of this.#history(row)) {
      if (now !== undefined && now < Date.parse(request.at) - DRIFT_MS) throw new ConnectorError("dependency_failed");
      if (request.operation === operation && request.status === 403) forbidden = true;
    }
    return refusalFor(stopReason(row.stopped), Math.min(limit, row.request_limit), row.used, () => forbidden);
  }

  *#history(row: Row): IterableIterator<StoredRequest> {
    let count = 0;
    for (const stored of this.#db.prepare("SELECT * FROM requests WHERE ref = ? ORDER BY reservation").all(row.ref)) {
      const request = stored as unknown as StoredRequest;
      if (request.reservation !== ++count || Object.keys(request).length !== REQUEST_FIELDS.length + 1
        || request.checksum !== requestChecksum(request)) throw new ConnectorError("dependency_failed");
      yield request;
    }
    if (count !== row.used) throw new ConnectorError("dependency_failed");
  }

  #transaction<T>(work: () => T, begin: "BEGIN" | "BEGIN IMMEDIATE" = "BEGIN IMMEDIATE"): T {
    return this.#guard(() => {
      this.#db.exec(begin);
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
