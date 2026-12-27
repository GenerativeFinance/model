/**
 * From the ledger of an earlier version to a new file with the present tables.
 *
 * The ledger never changes its own tables: it refuses such a file. An operator migrates it on purpose, into a place that
 * does not exist yet, and the old file is only read. The result is like that of a restore: halted, with a new epoch, so
 * every profile has to be activated and every approval given again, and with interrupted work settled. Only versions
 * whose tables are known exactly are read. Everything else is refused.
 */
import { existsSync, renameSync, rmSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { canonical, digest, type Json, sha256 } from "../policy/canonical.ts";
import type { Keyring } from "../policy/keyring.ts";
import { createTables, formatOf, Ledger, type LedgerFormat } from "../policy/ledger.ts";
import { Denied } from "../policy/reasons.ts";

/** Look at a file without changing it. `unreadable`: it is no database, or it does not exist. */
export function ledgerFormat(path: string): LedgerFormat | "unreadable" {
  if (!existsSync(path)) return "unreadable";
  let db: DatabaseSync | null = null;
  try {
    db = new DatabaseSync(path, { readOnly: true });
    return formatOf(db);
  } catch {
    return "unreadable";
  } finally {
    db?.close();
  }
}

export interface Migrated {
  readonly from: LedgerFormat;
  /** Rows of each table, which are the same in both files. */
  readonly rows: Readonly<Record<string, number>>;
  /** Heads of the audit chains as they were in the old file. Compare them with a checkpoint. */
  readonly heads: Readonly<Record<string, string>>;
  readonly interrupted: { readonly cancelled: number; readonly unknown: number; readonly failed: number };
  readonly minimum_epoch: number;
}

const names = (db: DatabaseSync): string[] => db.prepare("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").all().map((r) => String(r.name));
const columns = (db: DatabaseSync, table: string): string[] => db.prepare("SELECT name FROM pragma_table_info(?) ORDER BY cid").all(table).map((r) => String(r.name));
/** Digest of the whole content of these columns, in the order of the rows. */
function content(db: DatabaseSync, table: string, fields: readonly string[]): { rows: number; digest: string } {
  let [rows, running] = [0, ""];
  for (const row of db.prepare(`SELECT ${fields.map((f) => `"${f}"`).join(", ")} FROM "${table}" ORDER BY rowid`).iterate()) {
    rows++;
    running = sha256(`${running}${canonical(fields.map((f) => row[f] as Json))}`);
  }
  return { rows, digest: running };
}

export function migrate(source: string, target: string, keyring: Keyring, clock: () => number): Migrated {
  if (existsSync(target)) throw new Denied("restore_target_exists");
  const from = ledgerFormat(source);
  if (from === "unreadable" || from === "unknown") throw new Denied("integrity_failed");
  if (from === "current") throw new Denied("plan_mismatch");
  const staging = `${target}.migrating`;
  rmSync(staging, { force: true });
  const old = new DatabaseSync(source, { readOnly: true });
  try {
    const rows: Record<string, number> = {};
    const fresh = new DatabaseSync(staging, { enableForeignKeyConstraints: false });
    try {
      // One view of the old file, also when somebody still writes it.
      old.exec("BEGIN");
      if (old.prepare("PRAGMA integrity_check").get()?.integrity_check !== "ok") throw new Denied("integrity_failed");
      fresh.exec("PRAGMA synchronous=FULL;");
      createTables(fresh);
      if (canonical(names(old)) !== canonical(names(fresh))) throw new Denied("integrity_failed");
      fresh.exec("BEGIN");
      for (const table of names(old)) {
        const fields = columns(old, table);
        if (table === "control") fresh.exec("DELETE FROM control");
        const put = fresh.prepare(`INSERT INTO "${table}" (${fields.map((f) => `"${f}"`).join(", ")}) VALUES (${fields.map(() => "?").join(", ")})`);
        for (const row of old.prepare(`SELECT ${fields.map((f) => `"${f}"`).join(", ")} FROM "${table}" ORDER BY rowid`).iterate()) put.run(...fields.map((f) => row[f] as string | number | null));
        const [was, is] = [content(old, table, fields), content(fresh, table, fields)];
        if (digest(was) !== digest(is)) throw new Denied("integrity_failed");
        rows[table] = was.rows;
      }
      fresh.exec("COMMIT");
      if (fresh.prepare("PRAGMA foreign_key_check").all().length > 0) throw new Denied("integrity_failed");
    } finally {
      fresh.close();
    }
    const ledger = new Ledger(staging, keyring, clock); // It checks the tables and every chain.
    let result: Migrated;
    try {
      const heads = Object.fromEntries(ledger.journal.chains().map((chain) => [chain, ledger.journal.head(chain)!.digest]));
      const minimum_epoch = ledger.status().epoch + 1;
      ledger.engageHalt(minimum_epoch);
      result = { from, rows, heads, interrupted: ledger.recover(true), minimum_epoch };
    } finally {
      ledger.close();
    }
    renameSync(staging, target);
    return result;
  } catch (error) {
    throw error instanceof Denied ? error : new Denied("integrity_failed");
  } finally {
    old.close();
    rmSync(staging, { force: true });
  }
}
