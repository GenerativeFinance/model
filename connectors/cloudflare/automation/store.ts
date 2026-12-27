/**
 * Local memory of the monitoring: receipts of runbooks, leases, a halt, and what the patrol follows. One file, private to its
 * owner, on the machine that runs the patrol. It is no operational ledger: costs, attempts and approvals stay in
 * `gefi_model.ops`, and `ledger.ts` hands the receipts over.
 *
 * A write is on the disk before it returns. A damaged file is refused, and never read as an empty memory. The checks find
 * damage and careless edits. Whoever may write the file can also write a new one that fits, so they are no signature.
 */
import { chmodSync, closeSync, openSync } from "node:fs";
import { DatabaseSync, type SQLOutputValue } from "node:sqlite";
import { DAY, SignalError, digest } from "../metrics/basics.ts";
import type { Halt, HaltCause, HaltMemory } from "./autonomy.ts";
import type { Receipt, ReceiptPort } from "./engine.ts";
import type { Lease, LeaseStore } from "./lease.ts";
import type { PatrolMemory } from "./patrol.ts";

const SCHEMA = `
CREATE TABLE IF NOT EXISTS receipts (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, digest TEXT NOT NULL UNIQUE, id TEXT NOT NULL, runbook TEXT NOT NULL, target TEXT NOT NULL,
  at INTEGER NOT NULL, body TEXT NOT NULL, chain TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS receipts_by_target ON receipts (runbook, target, at);
CREATE INDEX IF NOT EXISTS receipts_by_id ON receipts (id);
CREATE TABLE IF NOT EXISTS anchor (one INTEGER PRIMARY KEY CHECK (one = 1), chain TEXT NOT NULL, dropped INTEGER NOT NULL, head TEXT NOT NULL, kept INTEGER NOT NULL,
  halts TEXT NOT NULL, leases TEXT NOT NULL, patrol TEXT) STRICT;
CREATE TABLE IF NOT EXISTS leases (key TEXT PRIMARY KEY, owner TEXT NOT NULL, fence INTEGER NOT NULL, expires_at INTEGER NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS halts (seq INTEGER PRIMARY KEY, cause TEXT, at INTEGER) STRICT;
CREATE TABLE IF NOT EXISTS patrol (one INTEGER PRIMARY KEY CHECK (one = 1), body TEXT NOT NULL) STRICT;
`;
/** The limits of the engine look back one day. Nothing younger than this may go. */
const KEEP = 2 * DAY;
export const MOST_BYTES = 16 * 1024 * 1024;
const ENDS: readonly Receipt["result"][] = ["succeeded", "failed", "unconfirmed", "refused"];

type Row = Record<string, SQLOutputValue>;
const damaged = (): SignalError => new SignalError("internal", "memory_damaged");
const link = (before: string, receipt: string): string => digest({ before, receipt });

export class MonitorStore implements ReceiptPort, LeaseStore, HaltMemory, PatrolMemory {
  readonly #db: DatabaseSync;

  constructor(path: string) {
    if (path !== ":memory:") {
      closeSync(openSync(path, "a", 0o600));
      chmodSync(path, 0o600);
    }
    this.#db = new DatabaseSync(path, { timeout: 5_000 });
    this.#db.exec("PRAGMA journal_mode = DELETE; PRAGMA synchronous = FULL;");
    this.#atomic(() => {
      // The anchor is made with the tables and never later. If it is missing then, something was removed.
      const fresh = this.#db.prepare("SELECT 1 FROM sqlite_schema LIMIT 1").get() === undefined;
      this.#db.exec(SCHEMA);
      if (fresh) this.#db.prepare("INSERT INTO anchor VALUES (1, 'start', 0, 'start', 0, ?, ?, NULL)").run(this.#sum("halts"), this.#sum("leases"));
    });
  }

  /** Digest of a small table. The anchor holds it, so a row that was removed or changed by hand is found. */
  #sum(table: "halts" | "leases"): string {
    return digest(this.#db.prepare(table === "halts" ? "SELECT * FROM halts ORDER BY seq" : "SELECT * FROM leases ORDER BY key").all().map((row) => ({ ...row })));
  }

  #whole(table: "halts" | "leases"): void { if (this.#sum(table) !== this.#anchor()[table]) throw damaged(); }

  close(): void { this.#db.close(); }

  #atomic<T>(work: () => T): T {
    this.#db.exec("BEGIN IMMEDIATE");
    try {
      const result = work();
      this.#db.exec("COMMIT");
      return result;
    } catch (error) {
      this.#db.exec("ROLLBACK");
      throw error;
    }
  }

  #anchor(): Row { const row = this.#db.prepare("SELECT * FROM anchor").get(); if (!row) throw damaged(); return row; }

  // Receipts

  async write(receipt: Receipt): Promise<void> {
    const { digest: stated, ...body } = receipt;
    if (digest(body) !== stated) throw new SignalError("invalid", "receipt_altered");
    this.#atomic(() => {
      if (this.#db.prepare("SELECT 1 FROM receipts WHERE digest = ?").get(stated)) return;
      const chain = link(String(this.#anchor()["head"]), stated);
      this.#db.prepare("INSERT INTO receipts (digest, id, runbook, target, at, body, chain) VALUES (?, ?, ?, ?, ?, ?, ?)")
        .run(stated, receipt.id, receipt.runbook, receipt.target, receipt.at, JSON.stringify(body), chain);
      this.#db.prepare("UPDATE anchor SET head = ?, kept = kept + 1").run(chain);
    });
  }

  async past(request: string, runbook: string, target: string, since: number): Promise<readonly Receipt[]> {
    // A receipt that is missing would make a limit look unused, so the whole chain is checked first.
    this.verify();
    const mine = this.#db.prepare("SELECT * FROM receipts WHERE id = ? OR (runbook = ? AND target = ?) ORDER BY seq").all(request, runbook, target).map((row) => this.#receipt(row));
    return mine.filter((r) => r.id === request || r.at >= since || (r.result === "started" && !mine.some((e) => e.id === r.id && ENDS.includes(e.result))));
  }

  #receipt(row: Row): Receipt {
    let body: Omit<Receipt, "digest">;
    try { body = JSON.parse(String(row["body"])) as Omit<Receipt, "digest">; } catch { throw damaged(); }
    const same = digest(body) === row["digest"] && body.id === row["id"] && body.runbook === row["runbook"] && body.target === row["target"] && body.at === row["at"];
    if (!same) throw damaged();
    return { ...body, digest: String(row["digest"]) };
  }

  /** Checks everything: the chain over all receipts, the halts, the leases and the patrol. */
  verify(): { readonly receipts: number; readonly dropped: number } {
    this.#whole("halts"); this.#whole("leases"); this.load();
    const anchor = this.#anchor();
    let chain = String(anchor["chain"]), count = 0;
    for (const row of this.#db.prepare("SELECT * FROM receipts ORDER BY seq").all()) {
      chain = link(chain, this.#receipt(row).digest);
      if (chain !== row["chain"]) throw damaged();
      count += 1;
    }
    if (chain !== anchor["head"] || count !== anchor["kept"]) throw damaged();
    return { receipts: count, dropped: Number(anchor["dropped"]) };
  }

  /**
   * Drops receipts, oldest first. It stops at the first that is young, or that began a run without an end. Such a start goes
   * only when a person has decided after it (`decidedAt` of the autonomy).
   */
  prune(now: number, decidedAt: number | null, keep = KEEP): number {
    if (!(keep >= KEEP)) throw new SignalError("invalid", "retention_too_short");
    this.verify();
    return this.#atomic(() => {
      let dropped = 0, chain: SQLOutputValue = null;
      for (const row of this.#db.prepare("SELECT * FROM receipts ORDER BY seq").all()) {
        const receipt = this.#receipt(row);
        if (now - receipt.at <= keep) break;
        const ended = receipt.result !== "started" || this.#db.prepare("SELECT body FROM receipts WHERE id = ?").all(receipt.id).some((r) => ENDS.includes((JSON.parse(String(r["body"])) as Receipt).result));
        if (!ended && !(decidedAt !== null && decidedAt > receipt.at)) break;
        this.#db.prepare("DELETE FROM receipts WHERE seq = ?").run(row["seq"] ?? null);
        dropped += 1; chain = row["chain"] ?? null;
      }
      if (dropped) this.#db.prepare("UPDATE anchor SET chain = ?, dropped = dropped + ?, kept = kept - ?").run(chain, dropped, dropped);
      return dropped;
    });
  }

  // Leases

  async read(key: string): Promise<Lease | null> {
    this.#whole("leases");
    const row = this.#db.prepare("SELECT * FROM leases WHERE key = ?").get(key);
    return row ? { key, owner: String(row["owner"]), fence: Number(row["fence"]), expiresAt: Number(row["expires_at"]) } : null;
  }

  async swap(key: string, expected: number, next: Lease): Promise<boolean> {
    return this.#atomic(() => {
      this.#whole("leases");
      const held = this.#db.prepare("SELECT fence FROM leases WHERE key = ?").get(key);
      if (Number(held?.["fence"] ?? 0) !== expected || next.key !== key || next.fence < expected) return false;
      this.#db.prepare("INSERT INTO leases VALUES (?, ?, ?, ?) ON CONFLICT (key) DO UPDATE SET owner = excluded.owner, fence = excluded.fence, expires_at = excluded.expires_at")
        .run(key, next.owner, next.fence, next.expiresAt);
      this.#db.prepare("UPDATE anchor SET leases = ?").run(this.#sum("leases"));
      return true;
    });
  }

  // Halt

  /** Each halt and each end of one is a row that stays. The last one counts, and a row without a cause is an end. */
  halted(): Halt | null {
    this.#whole("halts");
    const row = this.#db.prepare("SELECT * FROM halts ORDER BY seq DESC LIMIT 1").get();
    return row && row["cause"] !== null ? { cause: String(row["cause"]) as HaltCause, at: row["at"] === null ? null : Number(row["at"]) } : null;
  }

  remember(halt: Halt | null): void {
    this.#atomic(() => {
      const known = this.halted();
      // The first halt stays. Only its time may still be filled in.
      if (known === null ? halt === null : halt !== null && (known.at !== null || halt.at === null)) return;
      this.#db.prepare("INSERT INTO halts (cause, at) VALUES (?, ?)").run(halt === null ? null : (known?.cause ?? halt.cause), halt?.at ?? null);
      this.#db.prepare("UPDATE anchor SET halts = ?").run(this.#sum("halts"));
    });
  }

  // Patrol

  load(): string | null {
    const row = this.#db.prepare("SELECT * FROM patrol").get();
    const stated = this.#anchor()["patrol"];
    if (!row && stated === null) return null;
    const body = String(row?.["body"]);
    if (!row || digest(body) !== stated) throw damaged();
    return body;
  }

  save(body: string): void {
    if (Buffer.byteLength(body) > MOST_BYTES) throw new SignalError("unavailable", "memory_full");
    this.#atomic(() => {
      this.#db.prepare("INSERT INTO patrol VALUES (1, ?) ON CONFLICT (one) DO UPDATE SET body = excluded.body").run(body);
      this.#db.prepare("UPDATE anchor SET patrol = ?").run(digest(body));
    });
  }
}

// Text of values that JSON has no form for. A snapshot has maps, sets and large integers.

const TAG = "$is";
export function pack(value: unknown): string {
  return JSON.stringify(value, function (this: unknown, _key, item: unknown): unknown {
    if (item instanceof Map) return { [TAG]: "map", of: [...item] };
    if (item instanceof Set) return { [TAG]: "set", of: [...item] };
    if (typeof item === "bigint") return { [TAG]: "int", of: String(item) };
    if (typeof item === "function" || typeof item === "symbol" || (typeof item === "number" && !Number.isFinite(item))) throw new SignalError("internal", "value_not_storable");
    return item;
  });
}

export function unpack(text: string): unknown {
  try {
    return JSON.parse(text, (_key, item: unknown): unknown => {
      if (typeof item !== "object" || item === null || !Object.hasOwn(item, TAG)) return item;
      const { [TAG]: kind, of } = item as Record<string, unknown>;
      if (kind === "map") return new Map(of as [unknown, unknown][]);
      if (kind === "set") return new Set(of as unknown[]);
      if (kind === "int") return BigInt(of as string);
      throw damaged();
    });
  } catch { throw damaged(); }
}
