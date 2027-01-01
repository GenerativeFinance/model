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
 * `eraseInto` writes a new file that never held it. The old file, its copies and the resource at Cloudflare stay as they
 * are, and the receipt says so.
 * The file holds names and settings of the estate. It belongs to the host and is never an answer.
 */
import { closeSync, existsSync, openSync, rmSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { gunzipSync, gzipSync } from "node:zlib";
import { canonicalJson, compareText, digestOf, sha256 } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import { History, Ownership, type HistoryOptions, type OwnershipRecord, type Revocation, type SnapshotStore, type Subject, type Version } from "./history.ts";
import { freeze, sealSnapshot, type Snapshot, type SnapshotBody } from "./snapshot.ts";
import { EDGE_RULES, type Ref, type ResourceKind, type UnresolvedReference } from "./types.ts";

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
function readManifest(value: unknown): Manifest {
  const manifest = JSON.parse(String(value)) as Manifest | null;
  if (manifest?.format !== FORMAT || !Array.isArray(manifest.parts) ||
    !manifest.parts.every((part) => typeof part === "string" && /^[0-9a-f]{64}$/u.test(part))) {
    throw new InventoryError("invalid", "a snapshot manifest has an unknown format or invalid parts");
  }
  return manifest;
}

type Entry =
  | { readonly type: "version"; readonly digest: string; readonly chain: string }
  | { readonly type: "revoke"; readonly subject: Subject; readonly at: string }
  | { readonly type: "restore"; readonly subject: Subject; readonly at: string }
  | { readonly type: "owner"; readonly record: OwnershipRecord }
  | { readonly type: "erased"; readonly receipt: ErasureReceipt };

export const ERASURE = "gefi.cloudflare.archive-erasure.draft1";
export interface ErasureReceipt {
  readonly contract: typeof ERASURE;
  readonly subject: Subject;
  readonly at: string;
  /** Where the decision is written down, such as a ticket. */
  readonly basis: string;
  /** Head of the archive that the new file was made from. */
  readonly from: string;
  readonly versions: number;
  /** Resources left out, in any version. */
  readonly resources: number;
  /** References to them by resources that stay, now recorded as hidden. */
  readonly references: number;
  /** Names of erased resources that still occur in what stays, such as in a route or as the name of something else. */
  readonly names_left: number;
  /** What this receipt does not say, so that nobody reads it as more. */
  readonly not_erased: readonly ["the file it was made from", "copies and backups of that file", "answers given before", "the resource at the provider"];
}

export interface ErasureDecision {
  readonly at: string;
  readonly basis: string;
  /** Names under which the host recorded owners of the subject, when these are not inventory refs. */
  readonly owners?: readonly string[];
}

/**
 * - `shown`: in the file, and answers name it.
 * - `hidden`: no answer names it, and the file still holds it. A newer decision brings it back.
 * - `erased`: this file was written without it. A later decision cannot bring it back.
 * - `not_recorded`: never seen.
 */
export interface Disposition {
  readonly state: "shown" | "hidden" | "erased" | "not_recorded";
  /** Resources in the file that the subject covers. */
  readonly stored: number;
  readonly receipt: ErasureReceipt | null;
}

export interface ArchiveOptions extends Omit<HistoryOptions, "store"> {
  /** `head` as the host noted it elsewhere after the last write. */
  readonly expectedHead?: string;
  /**
   * The revocations in force now, as the host keeps them apart from the archive. A copy from last week does not know
   * what was revoked since. What it lacks is written into it before it answers anything.
   */
  readonly floor?: readonly Revocation[];
}

/** One stored part: which versions use it, and how much of it a set of resources concerns. */
export interface PartUse {
  readonly digest: string;
  readonly versions: number;
  /** Null: no resource says which account it belongs to. */
  readonly account: string | null;
  readonly named: ReadonlySet<Ref>;
}
/** What may be asked. Every change goes through the archive, or it would be gone after a restart. */
export type HistoryView = Omit<History, "append" | "revoke" | "restore">;

/** A retained reader must still observe closure and must not expose the in-memory mutators. */
function readView(history: History, usable: () => void): HistoryView {
  return Object.freeze<HistoryView>({
    get versions() { usable(); return history.versions; },
    get maxAgeMs() { usable(); return history.maxAgeMs; },
    get integration() { usable(); return history.integration; },
    get project() { usable(); return history.project; },
    get revocations() { usable(); return history.revocations; },
    numberOf: (...args) => { usable(); return history.numberOf(...args); },
    versionAt: (...args) => { usable(); return history.versionAt(...args); },
    stateAt: (...args) => { usable(); return history.stateAt(...args); },
    dependenciesAt: (...args) => { usable(); return history.dependenciesAt(...args); },
    servingAt: (...args) => { usable(); return history.servingAt(...args); },
    servingEvidenceAt: (...args) => { usable(); return history.servingEvidenceAt(...args); },
    servingChanges: (...args) => { usable(); return history.servingChanges(...args); },
    pictureAt: (...args) => { usable(); return history.pictureAt(...args); },
    coveredBy: (...args) => { usable(); return history.coveredBy(...args); },
    isRevoked: (...args) => { usable(); return history.isRevoked(...args); },
    searchAt: (...args) => { usable(); return history.searchAt(...args); },
    driftBetween: (...args) => { usable(); return history.driftBetween(...args); },
    eventsOf: (...args) => { usable(); return history.eventsOf(...args); },
    dependencyEventsOf: (...args) => { usable(); return history.dependencyEventsOf(...args); },
    revisionOf: (...args) => { usable(); return history.revisionOf(...args); },
  });
}

// Limit reuse by decoded input size. The parsed objects are released when the archive has finished replaying.
const REPLAY_CACHE_BYTES = 32 * 1024 * 1024;

class PartStore implements SnapshotStore {
  readonly #db: DatabaseSync;
  readonly #recent = new Map<string, Snapshot>();
  #replay: { readonly parts: Map<string, Part>; available: number } | null = null;
  constructor(db: DatabaseSync) {
    this.#db = db;
  }

  duringReplay(replay: () => void): void {
    this.#replay = { parts: new Map(), available: REPLAY_CACHE_BYTES };
    try {
      replay();
    } finally {
      this.#replay = null;
    }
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
    const { format: _format, parts, ...rest } = readManifest(row["manifest"]);
    const read = this.#db.prepare("SELECT data FROM parts WHERE digest=?");
    const loaded = parts.map((name): Part => {
      const cached = this.#replay?.parts.get(name);
      if (cached !== undefined) return cached;
      const data = read.get(name)?.["data"];
      if (!(data instanceof Uint8Array)) throw new InventoryError("unavailable", "a part of a recorded snapshot is missing");
      const decoded = gunzipSync(data);
      const text = decoded.toString("utf8");
      if (sha256(text) !== name) throw new InventoryError("conflict", "a part of a recorded snapshot was changed");
      const part = JSON.parse(text) as Part;
      if (this.#replay !== null && decoded.byteLength <= this.#replay.available) {
        this.#replay.parts.set(name, part);
        this.#replay.available -= decoded.byteLength;
      }
      return part;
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
  readonly #path: string;
  readonly #history: History;
  readonly #view: HistoryView;
  readonly #floor = new Set<string>();
  readonly #ownership = new Ownership();
  #head: string = sha256(FORMAT);
  #entries = 0;
  readonly #erasures: ErasureReceipt[] = [];
  /** After a failed write memory and disk may differ, so nothing more is answered from this object. */
  #broken = false;

  constructor(path: string, options: ArchiveOptions) {
    const { expectedHead, floor, ...rest } = options;
    this.#path = path;
    if (path !== ":memory:" && !existsSync(path)) closeSync(openSync(path, "wx", 0o600));
    this.#db = new DatabaseSync(path, { timeout: 1_000 });
    try {
      this.#db.exec("PRAGMA synchronous=FULL; PRAGMA trusted_schema=OFF; PRAGMA locking_mode=EXCLUSIVE; BEGIN EXCLUSIVE;");
      if (this.#db.prepare("SELECT count(*) AS n FROM sqlite_schema").get()?.["n"] === 0) this.#db.exec(SCHEMA);
      if (this.#db.prepare("PRAGMA user_version").get()?.["user_version"] !== 1) throw new InventoryError("invalid", "the archive has an unknown format");
      this.#db.exec("COMMIT");
      const store = new PartStore(this.#db);
      this.#history = new History({ ...rest, store });
      this.#view = readView(this.#history, () => this.#usable());
      // This handle holds SQLite's exclusive lock. Every part is checked on its first use during this open.
      store.duringReplay(() => this.#replay(store));
      if (expectedHead !== undefined && expectedHead !== this.#head) throw new InventoryError("conflict", "the archive is not in the state that was noted for it");
      if (floor !== undefined && floor.length > 0) this.#applyFloor(floor);
    } catch (error) {
      this.#db.close();
      if (error instanceof InventoryError) throw error;
      throw new InventoryError((error as { errcode?: number }).errcode === 5 ? "unavailable" : "invalid", "the archive cannot be opened");
    }
  }

  get history(): HistoryView {
    this.#usable();
    return this.#view;
  }

  get ownership(): Pick<Ownership, "ownerAt" | "changesOf"> {
    this.#usable();
    return {
      ownerAt: (...args) => { this.#usable(); return this.#ownership.ownerAt(...args); },
      changesOf: (...args) => { this.#usable(); return this.#ownership.changesOf(...args); },
    };
  }

  /** Digest over every entry so far. */
  get head(): string {
    return this.#head;
  }

  /** Where the file is. For the host, never for an answer. */
  get path(): string {
    return this.#path;
  }

  /** Every recorded snapshot, oldest first, with what is revoked. For checks by the host, never for an answer. */
  *snapshots(): Iterable<Snapshot> {
    this.#usable();
    const store = new PartStore(this.#db);
    for (const { digest } of this.#history.versions) {
      this.#usable();
      yield store.get(digest) as Snapshot;
    }
  }

  /** What each part holds of `refs`. Refuses a file with a part or a snapshot that no version accounts for. */
  partsNaming(refs: ReadonlySet<Ref>): readonly PartUse[] {
    this.#usable();
    const uses = new Map<string, number>();
    const versions = new Set(this.#history.versions.map((version) => version.digest));
    for (const row of this.#db.prepare("SELECT digest, manifest FROM snapshots").iterate()) {
      if (!versions.has(String(row["digest"]))) throw new InventoryError("conflict", "the archive holds a snapshot that no version names");
      for (const part of readManifest(row["manifest"]).parts) uses.set(part, (uses.get(part) ?? 0) + 1);
    }
    const found: PartUse[] = [];
    for (const row of this.#db.prepare("SELECT digest, data FROM parts ORDER BY digest").iterate()) {
      const digest = String(row["digest"]);
      const count = uses.get(digest);
      if (count === undefined) throw new InventoryError("conflict", "the archive holds a part that no snapshot uses");
      const text = gunzipSync(row["data"] as Uint8Array).toString("utf8");
      if (sha256(text) !== digest) throw new InventoryError("conflict", "a part of a recorded snapshot was changed");
      const part = JSON.parse(text) as Part;
      const named = new Set<Ref>();
      for (const [ref] of text.matchAll(REF)) if (refs.has(ref)) named.add(ref);
      found.push({ digest, versions: count, named, account: part.nodes[0]?.account ?? part.cells[0]?.account ?? part.gaps[0]?.account ?? null });
    }
    return found;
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
    this.#usable();
    if (this.#floor.has(subjectKey(subject))) throw new InventoryError("conflict", "the host still lists the revocation in force; reopen with current authority");
    this.#write(() => [this.#history.restore(subject, at), { type: "restore", subject, at }]);
  }

  assign(record: OwnershipRecord): void {
    this.#write(() => [this.#ownership.record(record), { type: "owner", record }]);
  }

  /** Whether something is shown, only hidden, or gone from this file. */
  dispositionOf(subject: Subject): Disposition {
    this.#usable();
    const stored = this.#history.coveredBy(subject).size;
    const receipt = this.#erasures.findLast((item) => sameSubject(item.subject, subject)) ?? null;
    if (stored === 0) return { state: receipt === null ? "not_recorded" : "erased", stored, receipt };
    return { state: this.#history.isRevoked(subject) ? "hidden" : "shown", stored, receipt };
  }

  get erasures(): readonly ErasureReceipt[] {
    return [...this.#erasures];
  }

  /**
   * Writes a new archive without the subject and what it contained, in any version. The subject has to be revoked first
   * and stays revoked in the new file, so a later scan does not show it again. This archive is only read.
   *
   * Everything about other resources stays as it was. The digests and the head change, because their content did, so
   * evidence that names the old chain has to be asked for again.
   */
  eraseInto(path: string, subject: Subject, decision: ErasureDecision): { readonly receipt: ErasureReceipt; readonly head: string } {
    const { receipts, head } = this.eraseAllInto(path, [subject], decision);
    return { receipt: receipts[0] as ErasureReceipt, head };
  }

  /** The same for several subjects in one pass, with a receipt for each. */
  eraseAllInto(path: string, subjects: readonly Subject[], decision: ErasureDecision): { readonly receipts: readonly ErasureReceipt[]; readonly head: string } {
    this.#usable();
    if (subjects.length === 0) throw new InventoryError("invalid", "name what to erase");
    if (subjects.some((subject) => !this.#history.isRevoked(subject))) throw new InventoryError("conflict", "revoke it first, so that no answer shows it while it is erased");
    if (decision.basis.trim() === "") throw new InventoryError("invalid", "an erasure needs a basis");
    if (existsSync(path)) throw new InventoryError("conflict", "the new archive needs a path that does not exist yet");
    const each = subjects.map((subject) => ({ subject, covered: this.#history.coveredBy(subject), references: new Set<string>() }));
    const covered = new Set(each.flatMap((item) => [...item.covered]));
    const gone = new Set(subjects.flatMap((subject) => ("account" in subject ? [subject.account] : [])));
    const store = new PartStore(this.#db);
    /** Name, and whose it was. */
    const names = new Map<string, Set<Ref>>();
    const left = new Set<string>();
    const target = new HistoryArchive(path, { maxAgeMs: this.#history.maxAgeMs });
    try {
      for (const row of this.#db.prepare("SELECT entry FROM journal ORDER BY number").all()) {
        const entry = JSON.parse(String(row["entry"])) as Entry;
        if (entry.type === "version") {
          const whole = store.get(entry.digest);
          if (whole === undefined) throw new InventoryError("unavailable", "a recorded snapshot is missing from the archive");
          for (const node of whole.nodes) if (covered.has(node.ref)) names.set(node.label, (names.get(node.label) ?? new Set()).add(node.ref));
          const { snapshot, hidden } = without(whole, covered, gone);
          for (const { key, to } of hidden) for (const item of each) if (item.covered.has(to)) item.references.add(key);
          target.append(snapshot);
        } else if (entry.type === "owner") {
          if (!covered.has(entry.record.resource) && decision.owners?.includes(entry.record.resource) !== true) target.assign(entry.record);
        } else if (entry.type === "erased") target.#note(entry.receipt);
        else target[entry.type](entry.subject, entry.at);
      }
      for (const text of target.#texts()) {
        for (const [ref] of text.matchAll(REF)) if (covered.has(ref)) throw new InventoryError("invalid", "the new archive would still name an erased resource");
        const words = new Set(text.match(WORD));
        for (const name of names.keys()) if (words.has(name) || (name.match(WORD)?.[0] !== name && text.includes(JSON.stringify(name).slice(1, -1)))) left.add(name);
      }
      const receipts = each.map(({ subject, covered: own, references }) => freeze<ErasureReceipt>({
        contract: ERASURE, subject, at: decision.at, basis: decision.basis, from: this.#head, versions: target.#history.versions.length, resources: own.size, references: references.size,
        names_left: [...left].filter((name) => [...(names.get(name) as Set<Ref>)].some((ref) => own.has(ref))).length,
        not_erased: ["the file it was made from", "copies and backups of that file", "answers given before", "the resource at the provider"],
      }));
      for (const receipt of receipts) target.#note(receipt);
      target.close();
      return { receipts, head: target.head };
    } catch (error) {
      target.close();
      // Written here a moment ago and never complete.
      if (path !== ":memory:") rmSync(path, { force: true });
      throw error;
    }
  }

  #note(receipt: ErasureReceipt): void {
    this.#write(() => [void this.#erasures.push(freeze(receipt)), { type: "erased", receipt }]);
  }

  /** Everything the file holds about the estate, as text. Revocations are left out: they name what they hide. */
  *#texts(): Iterable<string> {
    for (const row of this.#db.prepare("SELECT data FROM parts").iterate()) yield gunzipSync(row["data"] as Uint8Array).toString("utf8");
    for (const row of this.#db.prepare("SELECT manifest FROM snapshots").iterate()) yield String(row["manifest"]);
    for (const row of this.#db.prepare("SELECT entry FROM journal").iterate()) if ((JSON.parse(String(row["entry"])) as Entry).type === "owner") yield String(row["entry"]);
  }

  close(): void {
    this.#broken = true;
    if (this.#db.isOpen) this.#db.close();
  }

  #usable(): void {
    if (this.#broken) throw new InventoryError("unavailable", "the archive was closed or a write failed; open it again");
  }

  /** A rejected restore must leave the backup at its original head, including when a later floor entry fails. */
  #applyFloor(floor: readonly Revocation[]): void {
    const recorded = new Map(this.#history.revocations.map(({ subject, at }) => [subjectKey(subject), Date.parse(at)]));
    let head = this.#head;
    let entries = this.#entries;
    this.#db.exec("BEGIN IMMEDIATE");
    try {
      for (const { subject, at } of floor) {
        const key = subjectKey(subject);
        const when = Date.parse(at);
        if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?Z$/u.test(at) || !Number.isFinite(when) || this.#floor.has(key)) {
          throw new InventoryError("invalid", "the archive revocation floor is invalid");
        }
        if (when > (recorded.get(key) ?? -Infinity)) {
          this.#history.revoke(subject, at);
          head = this.#record({ type: "revoke", subject, at }, head, ++entries);
        }
        if (!this.#history.isRevoked(subject)) throw new InventoryError("conflict", "the archive holds a newer decision than a revocation that is in force");
        this.#floor.add(key);
      }
      this.#db.exec("COMMIT");
      this.#head = head;
      this.#entries = entries;
    } catch (error) {
      if (this.#db.isTransaction) this.#db.exec("ROLLBACK");
      throw error;
    }
  }

  #record(entry: Entry, head: string, number: number): string {
    const text = canonicalJson(entry);
    const chain = digestOf([head, number, text]);
    this.#db.prepare("INSERT INTO journal VALUES(?,?,?)").run(number, text, chain);
    return chain;
  }

  #write<T>(work: () => readonly [T, Entry]): T {
    this.#usable();
    this.#db.exec("BEGIN IMMEDIATE");
    let applied = false;
    try {
      const [result, entry] = work();
      applied = true;
      const chain = this.#record(entry, this.#head, this.#entries + 1);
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

  #replay(store: PartStore): void {
    for (const row of this.#db.prepare("SELECT number, entry, chain FROM journal ORDER BY number").iterate()) {
      const text = String(row["entry"]);
      this.#entries += 1;
      this.#head = digestOf([this.#head, this.#entries, text]);
      if (row["number"] !== this.#entries || row["chain"] !== this.#head) throw new InventoryError("conflict", "the journal of the archive was changed");
      const entry = JSON.parse(text) as Entry;
      if (entry.type === "owner") this.#ownership.record(entry.record);
      else if (entry.type === "erased") this.#erasures.push(freeze(entry.receipt));
      else if (entry.type !== "version") this.#history[entry.type](entry.subject, entry.at);
      else {
        const snapshot = store.get(entry.digest);
        if (snapshot === undefined) throw new InventoryError("unavailable", "a recorded snapshot is missing from the archive");
        if (this.#history.append(snapshot).chain !== entry.chain) throw new InventoryError("conflict", "a recorded version does not follow the one before it");
      }
    }
  }
}

const WORD = /[A-Za-z0-9_.-]+/gu;
const REF = /ref_[0-9a-f]{40}/gu;
const subjectKey = (subject: Subject): string => "ref" in subject ? `ref:${subject.ref}` : `account:${subject.account}`;
const sameSubject = (a: Subject, b: Subject): boolean => ("ref" in a ? "ref" in b && a.ref === b.ref : "account" in b && a.account === b.account);

/**
 * The snapshot as if the host had held these resources back when it was made. The reads of what stays keep their state:
 * the revocation, which is kept, prevents that the gap is ever taken for a proven absence.
 */
function without(snapshot: Snapshot, covered: ReadonlySet<Ref>, gone: ReadonlySet<string>): { readonly snapshot: Snapshot; readonly hidden: readonly { readonly key: string; readonly to: Ref }[] } {
  const { digest: _digest, schema: _schema, contentDigest: _content, ...body } = snapshot;
  const kinds = new Map(snapshot.nodes.map((node) => [node.ref, node.kind]));
  const cut = snapshot.edges.filter((edge) => covered.has(edge.to) && !covered.has(edge.from) && EDGE_RULES[edge.kind].dependency === "forward");
  const hidden = cut.map((edge): UnresolvedReference => ({ from: edge.from, edge: edge.kind, targetKind: kinds.get(edge.to) as ResourceKind, status: "hidden" }));
  const stays = (ref: Ref | null): boolean => ref === null || !covered.has(ref);
  return {
    hidden: cut.map((edge) => ({ key: `${edge.from}|${edge.kind}|${edge.to}`, to: edge.to })),
    snapshot: sealSnapshot({
      ...body,
      accounts: body.accounts.filter((item) => !gone.has(item.alias)),
      nodes: body.nodes.filter((node) => stays(node.ref)),
      edges: body.edges.filter((edge) => stays(edge.from) && stays(edge.to)),
      unresolved: [...body.unresolved.filter((item) => stays(item.from)), ...hidden],
      cells: body.cells.filter((cell) => !gone.has(cell.account) && stays(cell.parent)),
      gaps: body.gaps.filter((gap) => !gone.has(gap.account) && stays(gap.subject)),
    }),
  };
}
