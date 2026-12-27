/**
 * Keeps a history on the host's disk, so that it survives a restart. One SQLite file, one writer at a time.
 *
 * - A snapshot is stored in parts, one for each account. Parts are named by their digest, so an increment adds only the
 *   accounts it read again.
 * - Versions, revocations and ownership records go into one journal. Each entry carries a digest over all before it.
 * - A write is one transaction. After a crash the file holds the state before or after it, never half of it.
 * - Opening replays the journal through `History`, which checks every snapshot again. A damaged file is refused.
 *
 * The digests show an edit, not a rollback to an older copy of the whole file. Keep `head` somewhere else and pass it as
 * `expectedHead` to detect that. A revocation hides what it names from every answer but does not erase it from the file.
 * The file holds names and settings of the estate. It belongs to the host and is never an answer.
 */
import { closeSync, existsSync, openSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { gunzipSync, gzipSync } from "node:zlib";
import { canonicalJson, compareText, digestOf, sha256 } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import { History, Ownership, type HistoryOptions, type OwnershipRecord, type SnapshotStore, type Subject, type Version } from "./history.ts";
import { sealSnapshot, type Snapshot, type SnapshotBody } from "./snapshot.ts";

const FORMAT = "cf-discovery.archive/1";
const SCHEMA = `
CREATE TABLE parts(digest TEXT PRIMARY KEY, data BLOB NOT NULL) WITHOUT ROWID;
CREATE TABLE snapshots(digest TEXT PRIMARY KEY, manifest TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE journal(number INTEGER PRIMARY KEY, entry TEXT NOT NULL, chain TEXT NOT NULL);
PRAGMA user_version = 1;`;
const LISTS = ["nodes", "edges", "unresolved", "cells", "gaps"] as const;
type Part = Pick<SnapshotBody, (typeof LISTS)[number]>;
interface Manifest extends Omit<SnapshotBody, (typeof LISTS)[number]> {
  readonly format: typeof FORMAT;
  readonly parts: readonly string[];
}
type Entry =
  | { readonly type: "version"; readonly digest: string; readonly chain: string }
  | { readonly type: "revoke"; readonly subject: Subject; readonly at: string }
  | { readonly type: "restore"; readonly subject: Subject; readonly at: string }
  | { readonly type: "owner"; readonly record: OwnershipRecord };

export interface ArchiveOptions extends Omit<HistoryOptions, "store"> {
  /** `head` as the host noted it elsewhere after the last write. */
  readonly expectedHead?: string;
}
/** What may be asked. Every change goes through the archive, or it would be gone after a restart. */
export type HistoryView = Omit<History, "append" | "revoke" | "restore">;

class PartStore implements SnapshotStore {
  readonly #db: DatabaseSync;
  readonly #recent = new Map<string, Snapshot>();
  constructor(db: DatabaseSync) {
    this.#db = db;
  }

  put(snapshot: Snapshot): void {
    if (this.#db.prepare("SELECT 1 FROM snapshots WHERE digest=?").get(snapshot.digest) !== undefined) return;
    const { digest: _digest, schema: _schema, contentDigest: _content, nodes, edges, unresolved, cells, gaps, ...rest } = snapshot;
    const accountOf = new Map(nodes.map((node) => [node.ref, node.account]));
    const lists = {
      nodes: Map.groupBy(nodes, (item) => item.account), edges: Map.groupBy(edges, (item) => accountOf.get(item.from) as string), unresolved: Map.groupBy(unresolved, (item) => accountOf.get(item.from) ?? ""),
      cells: Map.groupBy(cells, (item) => item.account), gaps: Map.groupBy(gaps, (item) => item.account),
    };
    const accounts = [...new Set(LISTS.flatMap((name) => [...lists[name].keys()]))].sort(compareText);
    const insert = this.#db.prepare("INSERT OR IGNORE INTO parts VALUES(?,?)");
    const known = this.#db.prepare("SELECT 1 FROM parts WHERE digest=?");
    const parts = accounts.map((account) => {
      const text = canonicalJson(Object.fromEntries(LISTS.map((name) => [name, lists[name].get(account) ?? []])));
      const digest = sha256(text);
      if (known.get(digest) === undefined) insert.run(digest, gzipSync(text, { level: 1 }));
      return digest;
    });
    this.#db.prepare("INSERT OR IGNORE INTO snapshots VALUES(?,?)").run(snapshot.digest, canonicalJson({ format: FORMAT, ...rest, parts } satisfies Manifest));
    this.#remember(snapshot);
  }

  get(digest: string): Snapshot | undefined {
    const recent = this.#recent.get(digest);
    if (recent !== undefined) return recent;
    const row = this.#db.prepare("SELECT manifest FROM snapshots WHERE digest=?").get(digest);
    if (row === undefined) return undefined;
    const { format: _format, parts, ...rest } = JSON.parse(String(row["manifest"])) as Manifest;
    const read = this.#db.prepare("SELECT data FROM parts WHERE digest=?");
    const loaded = parts.map((name): Part => {
      const data = read.get(name)?.["data"];
      if (!(data instanceof Uint8Array)) throw new InventoryError("unavailable", "a part of a recorded snapshot is missing");
      const text = gunzipSync(data).toString("utf8");
      if (sha256(text) !== name) throw new InventoryError("conflict", "a part of a recorded snapshot was changed");
      return JSON.parse(text) as Part;
    });
    const snapshot = sealSnapshot({ ...rest, ...(Object.fromEntries(LISTS.map((name) => [name, loaded.flatMap((part) => part[name] as readonly unknown[])])) as unknown as Part) });
    // The digest covers every field, so an equal one means the snapshot that was checked when it was stored.
    if (snapshot.digest !== digest) throw new InventoryError("conflict", "a recorded snapshot does not match its digest");
    this.#remember(snapshot);
    return snapshot;
  }

  #remember(snapshot: Snapshot): void {
    this.#recent.set(snapshot.digest, snapshot);
    for (const digest of this.#recent.keys()) {
      if (this.#recent.size <= 2) break;
      this.#recent.delete(digest);
    }
  }
}

export class HistoryArchive {
  readonly #db: DatabaseSync;
  readonly #history: History;
  readonly #ownership = new Ownership();
  #head: string = sha256(FORMAT);
  #entries = 0;
  /** After a failed write memory and disk may differ, so nothing more is answered from this object. */
  #broken = false;

  constructor(path: string, options: ArchiveOptions) {
    const { expectedHead, ...rest } = options;
    if (path !== ":memory:" && !existsSync(path)) closeSync(openSync(path, "wx", 0o600));
    this.#db = new DatabaseSync(path, { timeout: 1_000 });
    try {
      this.#db.exec("PRAGMA synchronous=FULL; PRAGMA trusted_schema=OFF; PRAGMA locking_mode=EXCLUSIVE; BEGIN EXCLUSIVE;");
      if (this.#db.prepare("SELECT count(*) AS n FROM sqlite_schema").get()?.["n"] === 0) this.#db.exec(SCHEMA);
      if (this.#db.prepare("PRAGMA user_version").get()?.["user_version"] !== 1) throw new InventoryError("invalid", "the archive has an unknown format");
      this.#db.exec("COMMIT");
      this.#history = new History({ ...rest, store: new PartStore(this.#db) });
      this.#replay();
      if (expectedHead !== undefined && expectedHead !== this.#head) throw new InventoryError("conflict", "the archive is not in the state that was noted for it");
    } catch (error) {
      this.#db.close();
      if (error instanceof InventoryError) throw error;
      throw new InventoryError((error as { errcode?: number }).errcode === 5 ? "unavailable" : "invalid", "the archive cannot be opened");
    }
  }

  get history(): HistoryView {
    this.#usable();
    return this.#history;
  }

  get ownership(): Pick<Ownership, "ownerAt" | "changesOf"> {
    this.#usable();
    return this.#ownership;
  }

  /** Digest over every entry so far. */
  get head(): string {
    return this.#head;
  }

  append(snapshot: Snapshot): Version {
    return this.#write(() => {
      const version = this.#history.append(snapshot);
      return [version, { type: "version", digest: version.digest, chain: version.chain }];
    });
  }

  revoke(subject: Subject, at: string): void {
    this.#write(() => [this.#history.revoke(subject, at), { type: "revoke", subject, at }]);
  }

  restore(subject: Subject, at: string): void {
    this.#write(() => [this.#history.restore(subject, at), { type: "restore", subject, at }]);
  }

  assign(record: OwnershipRecord): void {
    this.#write(() => [this.#ownership.record(record), { type: "owner", record }]);
  }

  close(): void {
    this.#broken = true;
    this.#db.close();
  }

  #usable(): void {
    if (this.#broken) throw new InventoryError("unavailable", "the archive was closed or a write failed; open it again");
  }

  #write<T>(work: () => readonly [T, Entry]): T {
    this.#usable();
    this.#db.exec("BEGIN IMMEDIATE");
    let applied = false;
    try {
      const [result, entry] = work();
      applied = true;
      const text = canonicalJson(entry);
      const chain = digestOf([this.#head, this.#entries + 1, text]);
      this.#db.prepare("INSERT INTO journal VALUES(?,?,?)").run(this.#entries + 1, text, chain);
      this.#db.exec("COMMIT");
      this.#head = chain;
      this.#entries += 1;
      return result;
    } catch (error) {
      if (this.#db.isTransaction) this.#db.exec("ROLLBACK");
      // `History` checks its input before it changes anything. Any other fault leaves its state open.
      if (applied || !(error instanceof InventoryError)) this.#broken = true;
      throw error;
    }
  }

  #replay(): void {
    for (const row of this.#db.prepare("SELECT number, entry, chain FROM journal ORDER BY number").all()) {
      const text = String(row["entry"]);
      this.#entries += 1;
      this.#head = digestOf([this.#head, this.#entries, text]);
      if (row["number"] !== this.#entries || row["chain"] !== this.#head) throw new InventoryError("conflict", "the journal of the archive was changed");
      const entry = JSON.parse(text) as Entry;
      if (entry.type === "owner") this.#ownership.record(entry.record);
      else if (entry.type !== "version") this.#history[entry.type](entry.subject, entry.at);
      else {
        const snapshot = new PartStore(this.#db).get(entry.digest);
        if (snapshot === undefined) throw new InventoryError("unavailable", "a recorded snapshot is missing from the archive");
        if (this.#history.append(snapshot).chain !== entry.chain) throw new InventoryError("conflict", "a recorded version does not follow the one before it");
      }
    }
  }
}
