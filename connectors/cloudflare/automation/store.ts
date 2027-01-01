/**
 * Local memory of the monitoring: receipts of runbooks, leases, a halt, the use of the budget, and what the patrol follows.
 * One file for one environment of one project, private to its owner, on the machine that runs the patrol. Two tenants never
 * share a file, so neither can meet the history of the other, also when their targets have the same names. It is no
 * operational ledger: costs, attempts and approvals stay in `gefi_model.ops`, and `ledger.ts` hands the receipts over.
 *
 * Several processes may use one file. The store decides between them in one step each.
 *
 * A write is on the disk before it returns. A damaged file is refused, and never read as an empty memory. The checks find
 * damage and careless edits. Whoever may write the file can also write a new one that fits, so they are no signature.
 */
import { chmodSync, closeSync, openSync } from "node:fs";
import { DatabaseSync, type SQLOutputValue } from "node:sqlite";
import { DAY, SignalError, count, digest } from "../metrics/basics.ts";
import type { Halt, HaltCause, HaltMemory } from "./autonomy.ts";
import { ENDS, endsRun, type Owner, type Receipt, type ReceiptPort } from "./engine.ts";
import type { BudgetMemory } from "../cost/budget.ts";
import type { Lease, LeaseStore } from "./lease.ts";
import type { PatrolMemory } from "./patrol.ts";

const SCHEMA = `
CREATE TABLE receipts (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, digest TEXT NOT NULL UNIQUE, id TEXT NOT NULL, runbook TEXT NOT NULL, target TEXT NOT NULL,
  at INTEGER NOT NULL, result TEXT NOT NULL, fence INTEGER, body TEXT NOT NULL, chain TEXT NOT NULL
) STRICT;
CREATE INDEX receipts_by_target ON receipts (runbook, target, at);
CREATE INDEX receipts_started ON receipts (runbook, target, fence) WHERE result = 'started';
CREATE INDEX receipts_by_id ON receipts (id);
CREATE TABLE places (runbook TEXT NOT NULL, target TEXT NOT NULL, kept INTEGER NOT NULL, PRIMARY KEY (runbook, target)) STRICT, WITHOUT ROWID;
CREATE TABLE anchor (one INTEGER PRIMARY KEY CHECK (one = 1), project TEXT NOT NULL, env TEXT NOT NULL, chain TEXT NOT NULL, dropped INTEGER NOT NULL,
  head TEXT NOT NULL, kept INTEGER NOT NULL, halts TEXT NOT NULL, leases TEXT NOT NULL, patrol TEXT, budget TEXT) STRICT;
CREATE TABLE leases (key TEXT PRIMARY KEY, owner TEXT NOT NULL, fence INTEGER NOT NULL, expires_at INTEGER NOT NULL) STRICT;
CREATE TABLE halts (seq INTEGER PRIMARY KEY, cause TEXT, at INTEGER) STRICT;
CREATE TABLE patrol (one INTEGER PRIMARY KEY CHECK (one = 1), body TEXT NOT NULL) STRICT;
CREATE TABLE budget (one INTEGER PRIMARY KEY CHECK (one = 1), body TEXT NOT NULL) STRICT;
`;
/** Rises with the tables. A file of another form is refused, because its history would be read wrongly. */
const FORM = 2;
/** The limits of the engine look back one day. Nothing younger than this may go. */
const KEEP = 2 * DAY;
export const MOST_BYTES = 16 * 1024 * 1024;
/** Receipts that one read may return. A target with more than this in a day is not normal, and nothing may run there. */
export const MOST_ROWS = 10_000;

type Row = Record<string, SQLOutputValue>;
const damaged = (): SignalError => new SignalError("internal", "memory_damaged");
const link = (before: string, receipt: string): string => digest({ before, receipt });

/** How far this process has checked the chain. */
interface Checked { readonly seq: number; readonly head: string; readonly dropped: number }

export class MonitorStore implements ReceiptPort, LeaseStore, HaltMemory, PatrolMemory, BudgetMemory {
  readonly #db: DatabaseSync;
  readonly owner: Owner;
  #checked: Checked | null = null;

  /** With `mostPages` the file never grows beyond that. A write that would need more fails, and the automation halts. */
  constructor(path: string, owner: Owner, { mostPages }: { readonly mostPages?: number } = {}) {
    if (!owner.project || !owner.env) throw new SignalError("invalid", "owner_malformed");
    this.owner = { project: owner.project, env: owner.env };
    if (path !== ":memory:") {
      closeSync(openSync(path, "a", 0o600));
      chmodSync(path, 0o600);
    }
    this.#db = new DatabaseSync(path, { timeout: 5_000 });
    this.#db.exec("PRAGMA journal_mode = DELETE; PRAGMA synchronous = FULL;");
    if (mostPages !== undefined) this.#db.exec(`PRAGMA max_page_count = ${count(mostPages)}`);
    try {
      this.#atomic(() => {
        // The anchor is made with the tables and never later. If it is missing then, something was removed.
        if (this.#db.prepare("SELECT 1 FROM sqlite_schema LIMIT 1").get() === undefined) {
          this.#db.exec(`${SCHEMA} PRAGMA user_version = ${FORM};`);
          this.#db.prepare("INSERT INTO anchor VALUES (1, ?, ?, 'start', 0, 'start', 0, ?, ?, NULL, NULL)").run(owner.project, owner.env, this.#sum("halts"), this.#sum("leases"));
          return;
        }
        if (this.#db.prepare("PRAGMA user_version").get()?.["user_version"] !== FORM) throw new SignalError("invalid", "memory_of_other_form");
        const anchor = this.#db.prepare("SELECT project, env FROM anchor").get();
        if (anchor && (anchor["project"] !== owner.project || anchor["env"] !== owner.env)) throw new SignalError("denied", "memory_of_other_scope");
      });
    } catch (error) { this.#db.close(); throw error; }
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
      const known = this.#db.prepare("SELECT * FROM receipts WHERE id = ? ORDER BY seq").all(receipt.id).map((row) => this.#receipt(row));
      if (known.some((r) => r.request !== receipt.request)) throw new SignalError("conflict", "request_id_reused");
      if (receipt.result === "started") {
        if (known.some((r) => r.result === "started")) throw new SignalError("conflict", "request_already_started");
        const newest = this.#db.prepare("SELECT MAX(fence) AS fence FROM receipts WHERE runbook = ? AND target = ? AND result = 'started'").get(receipt.runbook, receipt.target);
        if (receipt.fence === null || Number(newest?.["fence"] ?? 0) >= receipt.fence) throw new SignalError("conflict", "lease_outdated");
      }
      if (receipt.result === "would_run" && receipt.fence !== null) {
        this.#whole("leases");
        const key = `${this.owner.project}/${this.owner.env}/${receipt.runbook}/${receipt.target}`;
        const lease = this.#db.prepare("SELECT fence, expires_at FROM leases WHERE key = ?").get(key);
        if (!lease || lease["fence"] !== receipt.fence || Number(lease["expires_at"]) <= receipt.at) throw new SignalError("conflict", "lease_outdated");
      }
      const chain = link(String(this.#anchor()["head"]), stated);
      this.#db.prepare("INSERT INTO receipts (digest, id, runbook, target, at, result, fence, body, chain) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")
        .run(stated, receipt.id, receipt.runbook, receipt.target, receipt.at, receipt.result, receipt.fence, JSON.stringify(body), chain);
      this.#db.prepare("INSERT INTO places VALUES (?, ?, 1) ON CONFLICT DO UPDATE SET kept = kept + 1").run(receipt.runbook, receipt.target);
      this.#db.prepare("UPDATE anchor SET head = ?, kept = kept + 1").run(chain);
    });
  }

  async past(request: string, runbook: string, target: string, since: number): Promise<readonly Receipt[]> {
    return this.#look(() => {
      // A receipt that is missing would make a limit look unused.
      this.#follow();
      const place = this.#db.prepare("SELECT kept FROM places WHERE runbook = ? AND target = ?").get(runbook, target);
      const here = this.#db.prepare("SELECT COUNT(*) AS n FROM receipts WHERE runbook = ? AND target = ?").get(runbook, target);
      if (Number(place?.["kept"] ?? 0) !== Number(here?.["n"])) throw damaged();
      const rows = this.#db.prepare(`
        SELECT * FROM receipts WHERE id = :request
        UNION SELECT * FROM receipts WHERE runbook = :runbook AND target = :target AND at >= :since
        UNION SELECT s.* FROM receipts s WHERE s.runbook = :runbook AND s.target = :target AND s.result = 'started'
          AND NOT EXISTS (SELECT 1 FROM receipts e WHERE e.id = s.id AND e.fence IS s.fence AND e.result IN (${ENDS.map((e) => `'${e}'`).join(", ")}))
        ORDER BY seq LIMIT ${MOST_ROWS + 1}`).all({ request, runbook, target, since });
      if (rows.length > MOST_ROWS) throw new SignalError("unavailable", "history_too_long");
      return rows.map((row) => this.#receipt(row));
    });
  }

  /** Several reads of one moment, so that a writer in between cannot look like damage. */
  #look<T>(work: () => T): T {
    if (this.#db.isTransaction) return work();
    this.#db.exec("BEGIN");
    try { return work(); } finally { this.#db.exec("COMMIT"); }
  }

  #receipt(row: Row): Receipt {
    let body: Omit<Receipt, "digest">;
    try { body = JSON.parse(String(row["body"])) as Omit<Receipt, "digest">; } catch { throw damaged(); }
    const same = digest(body) === row["digest"] && (["id", "runbook", "target", "at", "result", "fence"] as const).every((name) => body[name] === row[name]);
    if (!same) throw damaged();
    return { ...body, digest: String(row["digest"]) };
  }

  /**
   * Checks what came since this process last looked, by whichever process. The first look checks everything. A change by
   * hand to an older receipt of another target is found at the next start, or by `verify`.
   */
  #follow(): void {
    const anchor = this.#anchor(), dropped = Number(anchor["dropped"]);
    // After a cleaning, the place where this process stopped may be gone.
    const from = this.#checked?.dropped === dropped ? this.#checked : { seq: 0, head: String(anchor["chain"]), dropped };
    let { seq, head } = from;
    for (const row of this.#db.prepare("SELECT * FROM receipts WHERE seq > ? ORDER BY seq").iterate(seq)) {
      head = link(head, this.#receipt(row).digest);
      if (head !== row["chain"]) throw damaged();
      seq = Number(row["seq"]);
    }
    const count = Number(this.#db.prepare("SELECT COUNT(*) AS n FROM receipts").get()?.["n"]);
    if (head !== anchor["head"] || count !== anchor["kept"]) throw damaged();
    this.#checked = { seq, head, dropped };
  }

  /** Checks everything: the chain over all receipts, the halts, the leases, the budget and the patrol. */
  verify(): { readonly receipts: number; readonly dropped: number } {
    return this.#look(() => {
      this.#whole("halts"); this.#whole("leases"); this.load(); this.#used();
      this.#checked = null;
      this.#follow();
      const uneven = this.#db.prepare(`SELECT 1 FROM (SELECT runbook, target, kept AS n FROM places UNION ALL SELECT runbook, target, -COUNT(*) FROM receipts GROUP BY runbook, target)
        GROUP BY runbook, target HAVING SUM(n) <> 0 LIMIT 1`).get();
      if (uneven) throw damaged();
      const anchor = this.#anchor();
      return { receipts: Number(anchor["kept"]), dropped: Number(anchor["dropped"]) };
    });
  }

  /**
   * Drops receipts, oldest first. It stops at the first that is young, or that began a run without an end. Such a start goes
   * only when a person has decided after it (`decidedAt` of the autonomy). A clock that runs ahead does not make a receipt
   * old: its age counts from the newest receipt, or from now if that is earlier.
   */
  prune(now: number, decidedAt: number | null, keep = KEEP): number {
    if (!(keep >= KEEP)) throw new SignalError("invalid", "retention_too_short");
    return this.#atomic(() => {
      this.verify();
      const newest = this.#db.prepare("SELECT at FROM receipts ORDER BY seq DESC LIMIT 1").get();
      const today = Math.min(now, Number(newest?.["at"] ?? now));
      let dropped = 0, chain: SQLOutputValue = null;
      for (const row of this.#db.prepare("SELECT * FROM receipts ORDER BY seq").iterate()) {
        const receipt = this.#receipt(row);
        if (today - receipt.at <= keep) break;
        const ended = receipt.result !== "started" || this.#db.prepare("SELECT * FROM receipts WHERE id = ?").all(receipt.id).some((r) => endsRun(receipt, this.#receipt(r)));
        if (!ended && !(decidedAt !== null && decidedAt > receipt.at)) break;
        dropped = Number(row["seq"]); chain = row["chain"] ?? null;
      }
      if (!dropped) return 0;
      this.#db.prepare(`UPDATE places SET kept = kept - (SELECT COUNT(*) FROM receipts r WHERE r.runbook = places.runbook AND r.target = places.target AND r.seq <= ?)`).run(dropped);
      this.#db.exec("DELETE FROM places WHERE kept = 0");
      const gone = Number(this.#db.prepare("DELETE FROM receipts WHERE seq <= ?").run(dropped).changes);
      this.#db.prepare("UPDATE anchor SET chain = ?, dropped = dropped + ?, kept = kept - ?").run(chain, gone, gone);
      return gone;
    });
  }

  /**
   * A copy of the whole file for a backup. The copy is halted: what happened after it was made is missing from it, so its
   * limits can look unused. Only a newer decision of a person makes it work.
   */
  copyTo(path: string): void {
    this.verify();
    this.#db.prepare("VACUUM INTO ?").run(path);
    const copy = new MonitorStore(path, this.owner);
    try { copy.verify(); copy.remember({ cause: "ledger", at: null }); } finally { copy.close(); }
  }

  // Leases

  async read(key: string): Promise<Lease | null> {
    return this.#look(() => {
      this.#whole("leases");
      const row = this.#db.prepare("SELECT * FROM leases WHERE key = ?").get(key);
      return row ? { key, owner: String(row["owner"]), fence: Number(row["fence"]), expiresAt: Number(row["expires_at"]) } : null;
    });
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
    return this.#look(() => {
      this.#whole("halts");
      const row = this.#db.prepare("SELECT * FROM halts ORDER BY seq DESC LIMIT 1").get();
      return row && row["cause"] !== null ? { cause: String(row["cause"]) as HaltCause, at: row["at"] === null ? null : Number(row["at"]) } : null;
    });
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
    return this.#look(() => {
      const row = this.#db.prepare("SELECT * FROM patrol").get();
      const stated = this.#anchor()["patrol"];
      if (!row && stated === null) return null;
      const body = String(row?.["body"]);
      if (!row || digest(body) !== stated) throw damaged();
      return body;
    });
  }

  /** `before` is what the writer last read or wrote. If another observer wrote since then, nothing is stored. */
  save(body: string, before?: string | null): void {
    if (Buffer.byteLength(body) > MOST_BYTES) throw new SignalError("unavailable", "memory_full");
    this.#atomic(() => {
      if (before !== undefined && this.#anchor()["patrol"] !== (before === null ? null : digest(before))) throw new SignalError("conflict", "memory_moved_on");
      this.#db.prepare("INSERT INTO patrol VALUES (1, ?) ON CONFLICT (one) DO UPDATE SET body = excluded.body").run(body);
      this.#db.prepare("UPDATE anchor SET patrol = ?").run(digest(body));
    });
  }

  // Budget

  #used(): string | null {
    const row = this.#db.prepare("SELECT body FROM budget").get(), stated = this.#anchor()["budget"];
    if (!row && stated === null) return null;
    if (!row || digest(String(row["body"])) !== stated) throw damaged();
    return String(row["body"]);
  }

  readBudget(): string | null { return this.#look(() => this.#used()); }

  update<T>(work: (body: string | null) => { readonly body?: string; readonly result: T }): T {
    return this.#atomic(() => {
      const before = this.#used(), { body, result } = work(before);
      if (body !== undefined && body !== before) {
        this.#db.prepare("INSERT INTO budget VALUES (1, ?) ON CONFLICT (one) DO UPDATE SET body = excluded.body").run(body);
        this.#db.prepare("UPDATE anchor SET budget = ?").run(digest(body));
      }
      return result;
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
