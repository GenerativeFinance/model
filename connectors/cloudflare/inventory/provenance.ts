/**
 * Joins connector metadata to the records that decide what a dataset may be used for.
 *
 * Seeing a bucket, or being able to read it, says nothing about the right to use what is in it. So this module can
 * refuse, and it can say that it found no objection. It cannot permit: `needs_admission` hands the case to the
 * knowledge admission system, which owns that decision. Anything absent, unknown or expired counts as a refusal.
 */
import { compareText, digestOf } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import type { History } from "./history.ts";
import { freeze } from "./snapshot.ts";
import type { Clock } from "./ports.ts";
import type { Ref } from "./types.ts";

/** The six rights of the knowledge contracts. No right implies another. */
export const RIGHTS = ["storage", "index", "rag", "commercial", "training", "redistribution"] as const;
export type Right = (typeof RIGHTS)[number];

/** Rights that each use needs. The table equals `REQUIRES` in the knowledge policy, and a test compares the two. */
export const RIGHTS_FOR = {
  storage: ["storage"], index: ["storage", "index"], embedding: ["storage", "index"], rag: ["storage", "index", "rag"], retrieval: ["storage", "index", "rag"],
  commercial: ["storage", "commercial"], training: ["storage", "training"], redistribution: ["storage", "redistribution"], export: ["storage", "redistribution"],
} as const satisfies Readonly<Record<string, readonly Right[]>>;
export type Use = keyof typeof RIGHTS_FOR;

export interface RevisionId {
  readonly datasetId: string;
  readonly revision: string;
}
export interface Transformation {
  readonly id: string;
  readonly version: string;
  readonly codeDigest: string;
  readonly inputs: readonly RevisionId[];
}
export interface DatasetRevision extends RevisionId {
  /** SHA-256 of the exact bytes. Null until someone who may read them has done so. */
  readonly contentDigest: string | null;
  /** Newest publication time of any value inside. Null when the source does not say. */
  readonly vintage: string | null;
  readonly retrievedAt: string;
  readonly recordedAt: string;
  readonly recordedBy: string;
  /** Jurisdictions the data may be held and processed in, or `any`. Null: not established. */
  readonly jurisdictions: readonly string[] | "any" | null;
  /** The bytes may not be kept after this. Null: not established. */
  readonly retainUntil: string | null;
  /** How it was made from other revisions. Empty for data taken from a source. */
  readonly transformations: readonly Transformation[];
  /** Projects that may learn that the dataset exists. */
  readonly projects: readonly string[];
  /** Inventory refs of the resources that hold it. A crosswalk entry, not a permission. */
  readonly storedIn: readonly Ref[];
}
export interface RightsRecord extends RevisionId {
  readonly right: Right;
  readonly decision: "granted" | "denied" | "unknown";
  readonly basis: "owner_statement" | "licence_review" | "contract";
  readonly basisDigest: string;
  readonly decidedBy: string;
  readonly decidedAt: string;
  readonly expiresAt: string;
}
/** Approval of one specialist for named uses of one revision. It adds a condition and never replaces a right. */
export interface SpecialistRecord extends RevisionId {
  readonly specialist: string;
  readonly uses: readonly Use[];
  readonly decision: "approved" | "withdrawn";
  readonly decidedBy: string;
  readonly decidedAt: string;
  readonly expiresAt: string;
}

export interface UseRequest {
  readonly datasetId: string;
  readonly use: Use;
  readonly project: string;
  /** Null for a use without a specialist, such as storage by an operator. */
  readonly specialist: string | null;
  /** Where the work runs. */
  readonly jurisdiction: string | null;
  /** Take the revision that was published and retrieved by then. Without it, the current one. */
  readonly cutoff?: string;
  /** Refuse when the revision found is another one. */
  readonly revision?: string;
}

export type RefusalCode =
  | "dataset_unknown" | "no_revision_by_cutoff" | "revision_differs" | "revoked" | "digest_missing" | "vintage_unknown" | "jurisdiction_unknown" | "jurisdiction_not_covered"
  | "retention_unknown" | "retention_ended" | "right_absent" | "right_unknown" | "right_denied" | "right_expired" | "specialist_not_approved" | "storage_unknown" | "storage_unverified"
  | "storage_jurisdiction_differs" | "input_unknown" | "input_refused";
export interface Refusal {
  readonly code: RefusalCode;
  readonly right: Right | null;
  /** Null when the cause is an input that the asking project may not know of. */
  readonly subject: RevisionId | null;
}
export interface Judgement {
  readonly outcome: "refused" | "needs_admission";
  readonly refusals: readonly Refusal[];
  readonly request: UseRequest;
  readonly revision: (RevisionId & Pick<DatasetRevision, "contentDigest" | "vintage" | "retrievedAt">) | null;
  /** Every input the project may know of, nearest first. */
  readonly lineage: readonly RevisionId[];
  /** There are inputs that the project may not know of. */
  readonly withheldInputs: boolean;
  /** Digest over the rights and approvals this rests on. It changes with any of them. */
  readonly permissionDigest: string;
  readonly judgedAt: string;
  /**
   * The earliest expiry among what this rests on. Null for a refusal. With withheld inputs it is the time of the
   * judgement: ask again before each use, because a later date would tell when a hidden right ends.
   */
  readonly validUntil: string | null;
}

export interface StorageFact {
  readonly status: "present" | "expired" | "absent" | "unknown";
  /** As the provider reported it. Null when it reported none. */
  readonly jurisdiction: string | null;
}
/** What the connector knows of a place. It holds metadata only, and never whether the data may be used. */
export type StoragePort = (ref: Ref) => StorageFact;

/** Reads the newest state in a snapshot history. */
export function storageFrom(history: History, clock: Clock): StoragePort {
  return (ref) => {
    const state = history.stateAt(ref, new Date(clock.now()).toISOString());
    if (state.status !== "present") return { status: state.status === "absent" ? "absent" : "unknown", jurisdiction: null };
    const value = state.node.attrs["jurisdiction"];
    return { status: state.expired ? "expired" : "present", jurisdiction: typeof value === "string" ? value : null };
  };
}

const MAX_DEPTH = 32;
const IDENTIFIER = /^[A-Za-z0-9][A-Za-z0-9._:/@+#-]{0,127}$/u;
const DIGEST = /^[0-9a-f]{64}$/u;
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/u;
const TOKEN = /^[a-z][a-z0-9_-]{0,31}$/u;
const keyOf = ({ datasetId, revision }: RevisionId): string => `${datasetId}\n${revision}`;
const idOf = ({ datasetId, revision }: RevisionId): RevisionId => ({ datasetId, revision });

/** Append-only records of datasets, rights and approvals. It stores no data and no licence text. */
export class ProvenanceRegister {
  readonly #clock: Clock;
  readonly #storage: StoragePort;
  readonly #revisions = new Map<string, DatasetRevision[]>();
  readonly #byKey = new Map<string, DatasetRevision>();
  readonly #rights = new Map<string, RightsRecord>();
  readonly #approvals = new Map<string, SpecialistRecord>();
  readonly #revoked = new Set<string>();

  constructor(options: { readonly clock: Clock; readonly storage: StoragePort }) {
    this.#clock = options.clock;
    this.#storage = options.storage;
  }

  /** Adds a revision. The same bytes again change nothing. A digest that was missing can be filled in once. */
  add(input: DatasetRevision): void {
    const entry = freeze(structuredClone(input));
    this.#identifiers(entry.datasetId, entry.revision, entry.recordedBy, ...entry.projects, ...entry.storedIn);
    this.#past(entry.retrievedAt, entry.recordedAt);
    if (entry.contentDigest !== null) digest(entry.contentDigest);
    if (entry.retainUntil !== null) time(entry.retainUntil);
    if (time(entry.recordedAt) < time(entry.retrievedAt)) invalid("a revision cannot be recorded before it was retrieved");
    if (entry.vintage !== null && time(entry.vintage) > time(entry.retrievedAt)) invalid("data cannot be published after it was retrieved");
    if (Array.isArray(entry.jurisdictions) && (entry.jurisdictions.length === 0 || !entry.jurisdictions.every((item) => TOKEN.test(item)))) invalid("jurisdictions must be named, `any` or null");
    for (const { id, version, codeDigest, inputs } of entry.transformations) {
      this.#identifiers(id, version);
      digest(codeDigest);
      if (inputs.length === 0) invalid("a transformation needs an input");
      for (const item of inputs) {
        // Inputs come first. That also makes a cycle impossible.
        const source = this.#byKey.get(keyOf(item));
        if (source === undefined) throw new InventoryError("invalid", "an input is not on record");
        if (time(source.retrievedAt) > time(entry.retrievedAt)) invalid("an input was retrieved after its result");
        if (source.vintage !== null && (entry.vintage === null || time(entry.vintage) < time(source.vintage))) invalid("a result cannot be older than what it was made from");
      }
    }
    const key = keyOf(entry);
    const known = this.#byKey.get(key);
    const all = this.#revisions.get(entry.datasetId) ?? [];
    if (known !== undefined) {
      if (known.contentDigest !== null && entry.contentDigest === null) throw new InventoryError("conflict", "the digest of this revision is already on record");
      if (digestOf({ ...known, contentDigest: null }) !== digestOf({ ...entry, contentDigest: null }) || (known.contentDigest !== null && known.contentDigest !== entry.contentDigest)) throw new InventoryError("conflict", "this revision is on record with other content");
      all[all.indexOf(known)] = entry;
    } else {
      const last = all.at(-1);
      if (last !== undefined && (time(entry.recordedAt) < time(last.recordedAt) || time(entry.retrievedAt) < time(last.retrievedAt))) throw new InventoryError("stale", "a newer revision is already on record");
      all.push(entry);
    }
    this.#revisions.set(entry.datasetId, all);
    this.#byKey.set(key, entry);
  }

  /** False when a newer decision is already on record. At the same time a refusal wins. */
  decide(input: RightsRecord): boolean {
    const entry = { ...input };
    this.#decision(entry);
    digest(entry.basisDigest);
    if (!RIGHTS.includes(entry.right)) invalid("unknown right");
    if (!["owner_statement", "licence_review", "contract"].includes(entry.basis)) invalid("access to a resource is not a basis for a right");
    if (!["granted", "denied", "unknown"].includes(entry.decision)) invalid("unknown decision");
    return put(this.#rights, `${keyOf(entry)}\n${entry.right}`, entry, entry.decision !== "granted");
  }

  approve(input: SpecialistRecord): boolean {
    const entry = { ...input, uses: [...input.uses] };
    this.#decision(entry);
    this.#identifiers(entry.specialist);
    if (!entry.uses.every(isUse)) invalid("unknown use");
    if (!["approved", "withdrawn"].includes(entry.decision)) invalid("unknown decision");
    return put(this.#approvals, `${keyOf(entry)}\n${entry.specialist}`, entry, entry.decision !== "approved");
  }

  /** Withdraws a revision, or all revisions of a dataset, known or not. Permanent: a new grant does not undo it. */
  revoke(subject: { readonly datasetId: string; readonly revision?: string }): void {
    this.#identifiers(subject.datasetId, ...(subject.revision === undefined ? [] : [subject.revision]));
    this.#revoked.add(subject.revision === undefined ? subject.datasetId : keyOf({ datasetId: subject.datasetId, revision: subject.revision }));
  }

  /**
   * The revision in use at a cutoff: published and retrieved by then. A later one is never offered in its place. With a
   * project, revisions outside its boundary are passed over, so their dates cannot be found by trying cutoffs.
   */
  revisionAt(datasetId: string, cutoff: string, project: string | null): DatasetRevision | null {
    const limit = time(cutoff);
    // `add` refuses a vintage after its retrieval, so what was retrieved by the cutoff was also published by then.
    return (this.#revisions.get(datasetId) ?? []).findLast((item) => (project === null || item.projects.includes(project)) && item.vintage !== null && time(item.retrievedAt) <= limit) ?? null;
  }

  /** Datasets that rest on a revision, directly or not. These fall with it. Null instead of a project asks for the host. */
  dependents(subject: RevisionId, project: string | null): readonly RevisionId[] {
    const visible = (key: string): boolean => project === null || this.#byKey.get(key)?.projects.includes(project) === true;
    if (!visible(keyOf(subject))) return [];
    const found = new Map([[keyOf(subject), idOf(subject)]]);
    // Inputs are always on record before results, so one pass in that order finds all.
    for (const entry of this.#byKey.values()) if (inputsOf(entry).some((item) => found.has(keyOf(item)))) found.set(keyOf(entry), idOf(entry));
    found.delete(keyOf(subject));
    return [...found].filter(([key]) => visible(key)).map(([, id]) => id).sort((a, b) => compareText(keyOf(a), keyOf(b)));
  }

  /** Datasets of a project that a resource is on record as holding. */
  heldBy(ref: Ref, project: string): readonly RevisionId[] {
    return [...this.#byKey.values()].filter((entry) => entry.storedIn.includes(ref) && entry.projects.includes(project)).map(idOf);
  }

  /** Where the newest revision that the project may know of is on record as stored. */
  placesOf(datasetId: string, project: string): readonly Ref[] {
    return this.#revisions.get(datasetId)?.findLast((item) => item.projects.includes(project))?.storedIn ?? [];
  }

  judge(request: UseRequest): Judgement {
    if (!isUse(request.use)) invalid("unknown use");
    const now = this.#clock.now();
    const all = this.#revisions.get(request.datasetId) ?? [];
    const refusals = new Map<string, Refusal>();
    const evidence: unknown[] = [];
    const expiries: string[] = [];
    const lineage = new Map<string, RevisionId>();
    let withheldInputs = false;
    const refuse = (code: RefusalCode, subject: RevisionId | null, right: Right | null = null): void => {
      refusals.set(`${code}|${right}|${subject === null ? "" : keyOf(subject)}`, { code, right, subject });
    };
    const finish = (entry: DatasetRevision | null): Judgement => {
      const refused = refusals.size > 0;
      return {
        outcome: refused ? "refused" : "needs_admission", refusals: [...refusals.values()], request, lineage: [...lineage.values()], withheldInputs, judgedAt: seconds(now),
        revision: entry === null ? null : { ...idOf(entry), contentDigest: entry.contentDigest, vintage: entry.vintage, retrievedAt: entry.retrievedAt },
        permissionDigest: digestOf(evidence), validUntil: refused ? null : withheldInputs ? seconds(now) : (expiries.sort(compareText)[0] ?? null),
      };
    };
    // A project outside the boundary gets the answer for a dataset that does not exist.
    const last = all.findLast((item) => item.projects.includes(request.project));
    if (last === undefined) {
      refuse("dataset_unknown", null);
      return finish(null);
    }
    const chosen = request.cutoff === undefined ? last : this.revisionAt(request.datasetId, request.cutoff, request.project);
    if (chosen === null) {
      refuse("no_revision_by_cutoff", null);
      return finish(null);
    }
    if (request.revision !== undefined && request.revision !== chosen.revision) refuse("revision_differs", idOf(chosen));

    const visited = new Map([[keyOf(chosen), 0]]);
    const check = (entry: DatasetRevision, depth: number): void => {
      const visible = entry.projects.includes(request.project);
      const subject = visible ? idOf(entry) : null;
      const object = (code: RefusalCode, right: Right | null = null): void => (visible ? refuse(code, subject, right) : refuse("input_refused", null));
      if (this.#revoked.has(entry.datasetId) || this.#revoked.has(keyOf(entry))) object("revoked");
      if (entry.contentDigest === null) object("digest_missing");
      if (entry.vintage === null) object("vintage_unknown");
      if (entry.jurisdictions === null || request.jurisdiction === null) object("jurisdiction_unknown");
      else if (entry.jurisdictions !== "any" && !entry.jurisdictions.includes(request.jurisdiction)) object("jurisdiction_not_covered");
      if (entry.retainUntil === null) object("retention_unknown");
      else if (time(entry.retainUntil) <= now) object("retention_ended");
      else expiries.push(entry.retainUntil);
      for (const right of RIGHTS_FOR[request.use]) {
        const record = this.#rights.get(`${keyOf(entry)}\n${right}`);
        evidence.push([keyOf(entry), right, record === undefined ? null : digestOf(record)]);
        if (record === undefined) object("right_absent", right);
        else if (record.decision !== "granted") object(record.decision === "denied" ? "right_denied" : "right_unknown", right);
        else if (time(record.expiresAt) <= now) object("right_expired", right);
        else expiries.push(record.expiresAt);
      }
      if (request.specialist !== null) {
        const record = this.#approvals.get(`${keyOf(entry)}\n${request.specialist}`);
        evidence.push([keyOf(entry), "specialist", record === undefined ? null : digestOf(record)]);
        if (record === undefined || record.decision !== "approved" || !record.uses.includes(request.use) || time(record.expiresAt) <= now) object("specialist_not_approved");
        else expiries.push(record.expiresAt);
      }
      if (depth > MAX_DEPTH) return object("input_unknown");
      // A result may never be used more freely than what it was made from.
      for (const input of inputsOf(entry)) {
        const key = keyOf(input);
        if (visited.has(key)) continue;
        visited.set(key, depth + 1);
        const source = this.#byKey.get(key) as DatasetRevision;
        if (source.projects.includes(request.project)) lineage.set(key, idOf(input));
        else withheldInputs = true;
      }
    };
    // A Map visits entries that are added while it is walked, so the nearest inputs come first.
    for (const [key, depth] of visited) check(this.#byKey.get(key) as DatasetRevision, depth);
    this.#place(chosen, refuse);
    return finish(chosen);
  }

  /** The bytes must be where the crosswalk says. This can only add a refusal. */
  #place(entry: DatasetRevision, refuse: (code: RefusalCode, subject: RevisionId) => void): void {
    if (entry.storedIn.length === 0) refuse("storage_unknown", idOf(entry));
    for (const ref of entry.storedIn) {
      const { status, jurisdiction } = this.#storage(ref);
      if (status !== "present") refuse("storage_unverified", idOf(entry));
      // A provider that reports no jurisdiction gives no guarantee, so only `any` accepts it.
      else if (entry.jurisdictions !== "any" && !(jurisdiction !== null && entry.jurisdictions?.includes(jurisdiction))) refuse("storage_jurisdiction_differs", idOf(entry));
    }
  }

  #decision(entry: RevisionId & { readonly decidedBy: string; readonly decidedAt: string; readonly expiresAt: string }): void {
    this.#identifiers(entry.datasetId, entry.revision, entry.decidedBy);
    this.#past(entry.decidedAt);
    if (time(entry.expiresAt) <= time(entry.decidedAt)) invalid("a decision must hold for some time");
    if (!this.#byKey.has(keyOf(entry))) invalid("the decision is on a revision that is not on record");
  }

  #identifiers(...values: readonly string[]): void {
    if (!values.every((value) => IDENTIFIER.test(value))) invalid("malformed identifier");
  }

  #past(...times: readonly string[]): void {
    if (times.some((value) => time(value) > this.#clock.now())) invalid("a record cannot be from the future");
  }
}

function put<T extends { readonly decidedAt: string }>(records: Map<string, T>, key: string, entry: T, refusal: boolean): boolean {
  const known = records.get(key);
  if (known !== undefined && (time(entry.decidedAt) < time(known.decidedAt) || (time(entry.decidedAt) === time(known.decidedAt) && !refusal))) return digestOf(known) === digestOf(entry);
  records.set(key, entry);
  return true;
}

function inputsOf(entry: DatasetRevision): readonly RevisionId[] {
  return entry.transformations.flatMap((item) => item.inputs);
}

function isUse(value: string): value is Use {
  return Object.hasOwn(RIGHTS_FOR, value);
}

function invalid(message: string): never {
  throw new InventoryError("invalid", message);
}

function digest(value: string): void {
  if (!DIGEST.test(value)) invalid("malformed digest");
}

function time(value: string): number {
  const parsed = TIME.test(value) ? Date.parse(value) : Number.NaN;
  // Date.parse turns February 30 into March. The knowledge contracts refuse it.
  if (Number.isNaN(parsed) || seconds(parsed) !== value) invalid("a time must be `YYYY-MM-DDTHH:MM:SSZ`");
  return parsed;
}

function seconds(value: number): string {
  return `${new Date(value).toISOString().slice(0, 19)}Z`;
}
