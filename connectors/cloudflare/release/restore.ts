// What has to be true before work goes on after somebody put back a backup of the store.
//
// A store that was put back is whole and consistent, and it is old. Nothing in it says so. So the marks of this file are
// kept in a second store, the witness, which must never be part of that backup. The witness holds a record after every
// call, one line for each restore, and one line for each restore that was looked at and opened.
//
// Between those two lines the environment is closed: no job runs, nothing is written to its journal, and it is given to
// nobody. Opening compares four things that can each be from another day: the journal, the last record in the witness,
// the ledger of the approvals, and what the inventory sees now. Whatever does not fit is named. It sends nothing.
import { alias, canonical, closed, digest, integer, literal, Refusal, sealed, sha, sha256, text, time, list } from "../plans/core.ts";
import type { Json, JsonObject } from "../plans/core.ts";
import { stateDigest } from "../plans/plan.ts";
import type { ChangePlan } from "../plans/plan.ts";
import type { ResourceEvidence } from "../inventory/serving.ts";
import { appliedNames, historyKnown, schemaFit } from "../changes/state/migrations.ts";
import type { MigrationJournal } from "../changes/state/migrations.ts";
import type { Authority } from "./approval.ts";
import type { Joined, VersionEvidence } from "./evidence.ts";
import { Journal } from "./journal.ts";
import type { NamedLine, Receipt, State, Store } from "./journal.ts";

export const HOST_RECORD = "gefi.cloudflare.host-record.d1";
export const RESOLUTION = "gefi.cloudflare.restore-resolution.d1";

export interface Place {
  readonly project: string;
  readonly environment: string;
  readonly account: string;
}
export interface JobHead {
  readonly job: string;
  readonly seq: number;
  readonly head: string;
  readonly state: State;
  /** False when a command of it may be in effect and nobody could establish that. */
  readonly sure: boolean;
}
/** One resource as the inventory sees it now. Digests and handles only. */
export interface Sight {
  readonly ref: string;
  readonly kind: string;
  /** Session C's word. False also when a part of what serves was not read. */
  readonly usable: boolean;
  readonly observedAt: string | null;
  readonly snapshot: string | null;
  /** Null when the resource is not there. */
  readonly state: string | null;
  /** Every version, newest first, and those of them that serve. Null when the list was not read in full. Empty for other kinds. */
  readonly versions: readonly string[] | null;
  readonly active: readonly string[];
  /** How many files a database has applied, and the digest of exactly these files. Null when nobody read it, or when it fits no file. */
  readonly migration?: { readonly position: number; readonly digest: string | null } | null;
}
export interface HostRecord extends Place {
  readonly contract: typeof HOST_RECORD;
  readonly integration: "simulated";
  readonly at: string;
  /** The restore after which this record was made. 0 before the first one. */
  readonly generation: number;
  readonly epoch: number;
  /** Digest of Session B's newest audit checkpoint. */
  readonly approvals: string | null;
  readonly journal: string;
  readonly jobs: readonly JobHead[];
  readonly holder: string | null;
  /** The owner line that said so. */
  readonly owner: NamedLine;
  readonly resources: readonly Sight[];
  /** Versions of which nobody could say what they hold, already at that time. */
  readonly unexplained: readonly string[];
  readonly previous: string | null;
  readonly digest: string;
}

/** The present, as the host can show it. */
export interface Situation extends Place {
  /** The store that was put back. */
  readonly journal: Journal;
  readonly sights: readonly Sight[];
  readonly evidence: (version: string) => VersionEvidence | null;
  /** Versions from before this connector that a person vouched for. */
  readonly trusted: ReadonlySet<string>;
  readonly journals: Readonly<Record<string, MigrationJournal>>;
  readonly authority: Pick<Authority, "epoch" | "revoked">;
  readonly approvals: string | null;
}

/** These need better evidence. No person can decide them away. */
const DENIED = [
  "journal_damaged", "journal_diverged", "approval_checkpoint_missing", "approval_ledger_behind", "epoch_not_advanced",
  "inventory_incomplete", "inventory_older_than_checkpoint", "inventory_older_than_journal", "migration_history_unread",
] as const;
/** These need a person who looked at the provider. */
const HELD = [
  "checkpoint_missing", "owner_changed", "backup_stale", "unknown_send", "grant_changed", "state_unexplained", "origin_missing", "version_missing", "migration_behind", "migration_incompatible",
] as const;
export type Code = (typeof DENIED)[number] | (typeof HELD)[number];
export interface Finding {
  readonly code: Code;
  /** The job, resource or version that it is about. */
  readonly about: string | null;
}
export interface Reconciliation extends Place {
  readonly contract: "gefi.cloudflare.restore-reconciliation.d1";
  readonly integration: "simulated";
  readonly qualifies: false;
  readonly generation: number;
  readonly outcome: "accepted" | "held" | "denied";
  readonly findings: readonly Finding[];
  readonly checkpoint: string | null;
  readonly journal: string | null;
  readonly epoch: number;
  readonly resources: readonly { readonly ref: string; readonly state: string | null }[];
  /** Jobs that ended well. Nothing about them changes, however often a store is put back. */
  readonly verified: readonly string[];
  /** Names all of the above. A person signs this, so a decision about one situation says nothing about the next. */
  readonly digest: string;
}
export interface Opening {
  readonly state: "open" | "closed";
  /** Null when it is open. */
  readonly reason: string | null;
  readonly reconciliation: Reconciliation | null;
}

const key = (seq: number): string => String(seq).padStart(6, "0");
const early = (a: string | null, b: string): boolean => a === null || Date.parse(a) < Date.parse(b);

// ------------------------------------------------------------------------------------------------------- one record

function sure(receipts: readonly Receipt[]): boolean {
  const last = receipts.at(-1)!;
  if (["dispatched", "unknown_effect", "recovering"].includes(last.to)) return false;
  if (last.to === "verified" || last.reason === "recovered") return true;
  const effect = receipts.findLast((item) => item.to === "failed" && item.facts["effect"] !== undefined)?.facts["effect"];
  return effect === undefined || effect === "none" || effect === "uploaded_not_active" || effect === "active";
}
function headsOf(journal: Journal): JobHead[] {
  return journal.jobs().map((job) => {
    const receipts = journal.read(job);
    const last = receipts.at(-1)!;
    return { job, seq: last.seq, head: last.digest, state: last.to, sure: sure(receipts) };
  });
}
export const scopeKey = ({ project, environment, account }: Place): string => `${project} ${environment} ${account}`;
const placeOf = ({ project, environment, account }: Place): Place => ({ project, environment, account });
const unexplained = ({ sights, evidence, trusted }: Pick<Situation, "sights" | "evidence" | "trusted">): string[] =>
  [...new Set(sights.flatMap((sight) => sight.versions ?? []).filter((version) => evidence(version) === null && !trusted.has(version)))].sort();
const journalDigest = (jobs: readonly JobHead[], holder: string | null): string => digest({ jobs, holder } as unknown as Json);

/** From Session C's evidence and the joined inventory, so that one word decides whether a reading may be used. */
export function sightOf(ref: string, evidence: ResourceEvidence, inventory: Joined, journals: Situation["journals"]): Sight {
  const about = { ref, observedAt: evidence.observedAt, snapshot: evidence.snapshot };
  if (evidence.state === "absent" && !evidence.expired) return { ...about, kind: "absent", usable: true, state: null, versions: [], active: [] };
  const seen = evidence.usable ? inventory.observe(ref) : null;
  if (seen === null) return { ...about, kind: "unknown", usable: false, state: null, versions: null, active: [] };
  const whole = seen.kind !== "worker" || !inventory.gaps(ref).some((gap) => gap === "versions_not_read_in_full" || gap === "version_order_unknown" || gap === "version_not_named" || gap === "serving_unknown");
  const active = ((seen.state as JsonObject)["active"] ?? []) as unknown as readonly { version: string }[];
  return {
    ...about, kind: seen.kind, usable: whole, state: stateDigest(seen), versions: seen.kind !== "worker" ? [] : whole ? inventory.names(ref) : null, active: active.map((item) => item.version),
    ...(seen.kind === "d1_database" ? { migration: positionOf(seen.state, journals[ref]) } : {}),
  };
}
/** Null unless the applied files are known by name and are the first ones of the reviewed files. */
export function positionOf(state: Json, files: MigrationJournal | undefined): { position: number; digest: string | null } | null {
  if (files === undefined || !historyKnown(state)) return null;
  const applied = appliedNames(state);
  return applied.every((name, index) => files.migrations[index]?.name === name) ? { position: applied.length, digest: files.prefixes[applied.length] ?? null } : null;
}

// --------------------------------------------------------------------------------------------------- the comparison

function lastConfirmed(journal: Journal): Map<string, { at: string; state: Json }> {
  const found = new Map<string, { at: string; state: Json }>();
  for (const job of journal.jobs()) {
    const receipts = journal.read(job);
    for (const { at, facts } of receipts) {
      if (facts["confirmedStep"] === undefined) continue;
      const change = receipts.find((item) => item.to === "dispatched" && item.step === facts["confirmedStep"])!.change!;
      if (!early(at, found.get(change)?.at ?? at)) found.set(change, { at, state: facts["confirmed"] ?? null });
    }
  }
  return found;
}

/** Compares, and decides nothing that is open. The same situation gives the same digest. */
export function reconcile(now: Situation, noted: HostRecord | null, generation: number): Reconciliation {
  const found = new Map<string, Finding>();
  const add = (code: Code, about: string | null = null): void => void found.set(`${code} ${about ?? ""}`, { code, about });
  const { journal, authority } = now;
  const epoch = authority.epoch();

  let jobs: readonly JobHead[] = [];
  let head: string | null = null;
  try {
    jobs = headsOf(journal);
    journal.checkOwners(scopeKey(now));
    const holder = journal.holder(scopeKey(now));
    head = journalDigest(jobs, holder);
    // The owner may have changed since the last record, but then the line of that record is still there.
    if (noted !== null && noted.holder !== holder && !journal.hasOwnerLine(scopeKey(now), noted.owner)) add("owner_changed", noted.holder ?? holder);
  } catch (error) {
    if (!(error instanceof Refusal)) throw error;
    add("journal_damaged");
  }
  if (noted === null) add("checkpoint_missing");
  for (const old of head === null ? [] : (noted?.jobs ?? [])) {
    const receipts = journal.read(old.job);
    if (receipts.length < old.seq) {
      if (!old.sure) add("unknown_send", old.job); // The old store does not know it. The witness does.
      const last = receipts.at(-1);
      // What is left has to be a part of what there was. That is known only for the very receipts, so a shorter chain is old, not wrong.
      add("backup_stale", last === undefined ? old.job : last.job);
    } else if (receipts[old.seq - 1]!.digest !== old.head) add("journal_diverged", old.job);
  }

  // The approvals. Moving the epoch is what makes every approval from before useless, so without it nothing is safe.
  const spent = head === null ? [] : jobs.flatMap(({ job, state }) => journal.read(job).flatMap((item): { id: string; epoch: number; open: boolean }[] => {
    const { approvalId: id, epoch: at } = item.facts;
    return item.reason === "approval_held" && typeof id === "string" && typeof at === "number" ? [{ id, epoch: at, open: !["verified", "failed", "halted"].includes(state) }] : [];
  }));
  if (now.approvals === null) add("approval_checkpoint_missing");
  const newest = Math.max(noted?.epoch ?? 0, ...spent.map((item) => item.epoch));
  if (epoch < newest) add("approval_ledger_behind");
  else if (epoch === newest) add("epoch_not_advanced");
  for (const { id, open } of spent) if (open && authority.revoked(id)) add("grant_changed", id);
  for (const { job, sure: known } of jobs) if (!known) add("unknown_send", job);

  // The world.
  const confirmed = head === null ? new Map<string, { at: string; state: Json }>() : lastConfirmed(journal);
  const sent = new Map<string, string>();
  const uploads = new Map<string, string>();
  if (head !== null) for (const { job } of jobs) for (const { change, at, facts } of journal.read(job)) {
    if (change === null) continue;
    if (!early(at, sent.get(change) ?? at)) sent.set(change, at);
    if (typeof facts["version"] === "string") uploads.set(facts["version"], change);
  }
  const before = new Map((noted?.resources ?? []).map((item) => [item.ref, item]));
  const seen = new Map(now.sights.map((item) => [item.ref, item]));
  for (const ref of new Set([...before.keys(), ...confirmed.keys(), ...sent.keys()])) if (!seen.has(ref)) add("inventory_incomplete", ref);
  for (const sight of now.sights) {
    const { ref, usable, observedAt, state, versions, migration } = sight;
    const old = before.get(ref);
    const mine = confirmed.get(ref);
    if (!usable || versions === null) {
      add("inventory_incomplete", ref);
      continue;
    }
    if (old !== undefined && old.observedAt !== null && early(observedAt, old.observedAt)) add("inventory_older_than_checkpoint", ref);
    if (sent.has(ref) && early(observedAt, sent.get(ref)!)) add("inventory_older_than_journal", ref);
    // The newer of the two says what should be there. In the same second either may.
    const wanted = [
      ...(old !== undefined && (mine === undefined || !early(old.observedAt, mine.at)) ? [old.state] : []),
      ...(mine !== undefined && (old === undefined || early(old.observedAt, mine.at) || old.observedAt === mine.at) ? [mine.state] : []),
    ];
    if (wanted.length > 0 && !wanted.includes(state)) add("state_unexplained", ref);
    for (const [version, change] of uploads) if (change === ref && !versions.includes(version)) add("version_missing", version);
    if (migration === undefined) continue;
    if (migration === null) add("migration_history_unread", ref);
    else {
      const past = old?.migration;
      if (past !== undefined && past !== null && migration.position < past.position) add("migration_behind", ref);
      const files = now.journals[ref];
      if (past !== undefined && past !== null && migration.position >= past.position && (files?.prefixes[past.position] ?? null) !== past.digest) add("migration_incompatible", ref);
    }
  }
  const known = new Set(noted?.unexplained ?? []);
  for (const version of unexplained(now)) if (!known.has(version)) add("origin_missing", version);
  // Does the code that serves fit the databases as they are now?
  for (const version of now.sights.flatMap((sight) => sight.active)) for (const need of now.evidence(version)?.databases ?? []) {
    const files = now.journals[need.ref];
    const at = seen.get(need.ref)?.migration;
    if (at === undefined || at === null || files === undefined) add("migration_history_unread", need.ref);
    else if (schemaFit(files, need.position, at.position) !== "fits") add("migration_incompatible", need.ref);
  }

  const findings = [...found.entries()].sort(([a], [b]) => (a < b ? -1 : 1)).map(([, item]) => item);
  const outcome = findings.some(({ code }) => (DENIED as readonly string[]).includes(code)) ? "denied" as const : findings.length > 0 ? "held" as const : "accepted" as const;
  const body = {
    contract: "gefi.cloudflare.restore-reconciliation.d1", integration: "simulated", qualifies: false, ...placeOf(now), generation, outcome, findings,
    checkpoint: noted?.digest ?? null, journal: head, epoch, resources: now.sights.map(({ ref, state }) => ({ ref, state })).sort((a, b) => (a.ref < b.ref ? -1 : 1)),
    verified: jobs.filter((item) => item.state === "verified").map((item) => item.job),
  } as const;
  return sealed({ ...body, digest: digest(body) });
}

// --------------------------------------------------------------------------------------------------------- the gate

/** What the engine asks. Without one, a store counts as never put back. */
export interface Fence {
  /** Why nothing may run or be written in this environment. */
  closed(): string | null;
  /** Why this plan may send nothing more. What it already sent can still be settled by reading. */
  outdated(plan: ChangePlan): string | null;
}

const SIGNED = closed({
  contract: literal(RESOLUTION), reconciliation: sha, project: alias, environment: literal("dev", "staging", "prod"), account: alias, generation: integer(1, 1_000_000), epoch: integer(1, 1_000_000_000),
  findings: list(text(/^[a-z_]{1,60}$/), 64, 1), issuedAt: time, expiresAt: time,
});
const LONGEST_MS = 3_600_000;

interface Begun {
  readonly generation: number;
  readonly by: string;
  readonly at: string;
}
interface Opened {
  readonly at: string;
  readonly by: string | null;
  readonly reconciliation: Reconciliation;
}

export class RestoreGate implements Fence {
  readonly #witness: Store;
  readonly #place: Place;
  readonly #folder: string;
  /** `witness` must be kept apart from the store that a backup holds. */
  constructor(witness: Store, place: Place) {
    this.#witness = witness;
    this.#place = placeOf(place);
    this.#folder = sha256(scopeKey(place));
  }

  #lines<T>(kind: string): T[] {
    return this.#witness.list(`${kind}/${this.#folder}`).map((name, index) => {
      const line = this.#witness.get(`${kind}/${this.#folder}/${name}`);
      if (line === null || name !== key(index + 1)) throw new Refusal("witness_damaged", "a line of the witness is missing");
      return JSON.parse(line) as T;
    });
  }

  /** The last record, after the whole chain was checked. Null when there is none. */
  noted(): HostRecord | null {
    let last: HostRecord | null = null;
    for (const line of this.#lines<HostRecord>("notes")) {
      const { digest: own, ...body } = line;
      if (body.contract !== HOST_RECORD || body.previous !== (last?.digest ?? null) || digest(body) !== own) throw new Refusal("witness_damaged", "a record is not what was written");
      last = line;
    }
    return last;
  }
  /** Written by the host after every call. It is refused while the environment is closed, so a store that is in doubt can never become the measure. */
  note(now: Situation, at: string): HostRecord {
    if (this.closed() !== null) throw new Refusal("restore_not_reconciled", "a store in doubt is not recorded as the truth");
    const last = this.noted();
    const jobs = headsOf(now.journal);
    const holder = now.journal.holder(scopeKey(now));
    const body = {
      contract: HOST_RECORD, integration: "simulated", at, ...this.#place, generation: this.generation(), epoch: now.authority.epoch(), approvals: now.approvals,
      journal: journalDigest(jobs, holder), jobs, holder, owner: now.journal.ownerLine(scopeKey(now)), resources: now.sights, unexplained: unexplained(now), previous: last?.digest ?? null,
    } as const;
    const record = sealed({ ...body, digest: digest(body) }) as HostRecord;
    if (!this.#witness.putOnce(`notes/${this.#folder}/${key(this.#witness.list(`notes/${this.#folder}`).length + 1)}`, canonical(record))) throw new Refusal("journal_conflict", "another process wrote this record first");
    return record;
  }

  generation(): number {
    return this.#lines<Begun>("restores").length;
  }
  /** Closes the environment. The one who begins last is the only one who can open it. */
  begin(by: string, at: string): number {
    for (;;) {
      const generation = this.generation() + 1;
      if (this.#witness.putOnce(`restores/${this.#folder}/${key(generation)}`, canonical({ generation, by, at }))) return generation;
    }
  }
  /** At the start of a process. A store that lacks what the witness holds was put back, even if nobody said so. */
  watch(journal: Journal, at: string): boolean {
    const noted = this.noted();
    if (noted === null || this.closed() !== null || noted.generation < this.generation()) return this.closed() !== null;
    const whole = (): boolean => noted.jobs.every((old) => journal.read(old.job)[old.seq - 1]?.digest === old.head);
    try {
      if (whole()) return false;
    } catch (error) {
      if (!(error instanceof Refusal)) throw error;
    }
    this.begin("_noticed", at);
    return true;
  }

  #opened(generation: number): Opened | null {
    const line = this.#witness.get(`opened/${this.#folder}/${key(generation)}`);
    return line === null ? null : (JSON.parse(line) as Opened);
  }
  closed(): string | null {
    const generation = this.generation();
    return generation === 0 || this.#opened(generation) !== null ? null : "restore_not_reconciled";
  }
  outdated(plan: ChangePlan): string | null {
    const generation = this.generation();
    if (generation === 0) return null;
    const opened = this.#opened(generation);
    if (opened === null) return "restore_not_reconciled";
    return plan.createdAt <= opened.at ? "plan_from_before_restore" : null;
  }

  /**
   * Looks again and opens, if everything fits or if a person decided about exactly this. Calling it again changes
   * nothing. It can be cut off at any point: until its one line is written, the environment stays closed.
   */
  open(generation: number, look: () => Situation, authority: Authority, clock: () => string, decision: unknown = null): Opening {
    const closed = (reason: string, reconciliation: Reconciliation | null = null): Opening => ({ state: "closed", reason, reconciliation });
    if (generation < 1 || generation !== this.generation()) return closed("restore_superseded");
    const done = this.#opened(generation);
    if (done !== null) return { state: "open", reason: null, reconciliation: done.reconciliation };
    const stopped = authority.halted();
    if (stopped !== null) return closed(stopped);
    const now = look();
    if (scopeKey(now) !== scopeKey(this.#place)) return closed("restore_other_environment");
    const result = reconcile(now, this.noted(), generation);
    let by: string | null = null;
    if (result.outcome === "denied") return closed("evidence_insufficient", result);
    if (result.outcome === "held") {
      if (decision === null) return closed("person_needed", result);
      const verdict = this.#decided(decision, result, authority, clock());
      if (typeof verdict === "string") return closed(verdict, result);
      by = verdict.principal;
    }
    this.#witness.putOnce(`opened/${this.#folder}/${key(generation)}`, canonical({ at: clock(), by, reconciliation: result }));
    // Somebody else may have begun in between. Then this line opens nothing.
    return this.closed() === null ? { state: "open", reason: null, reconciliation: this.#opened(generation)!.reconciliation } : closed("restore_superseded", result);
  }

  #decided(envelope: unknown, about: Reconciliation, authority: Authority, now: string): { principal: string } | string {
    const signed = authority.verify(envelope);
    if (signed === null) return "signature_invalid";
    if (signed.kind !== "human") return "approver_not_human";
    if (!signed.capabilities.includes("H")) return "approver_lacks_capability";
    if (signed.principal === this.#lines<Begun>("restores").at(-1)!.by) return "self_approval";
    try {
      SIGNED(signed.payload, "decision");
    } catch (error) {
      if (error instanceof Refusal) return "decision_malformed";
      throw error;
    }
    const decision = signed.payload as { reconciliation: string; generation: number; epoch: number; findings: readonly string[]; issuedAt: string; expiresAt: string } & Place;
    const codes = [...new Set(about.findings.map((item) => item.code))].sort();
    if (decision.reconciliation !== about.digest || scopeKey(decision) !== scopeKey(about) || decision.generation !== about.generation || canonical(decision.findings) !== canonical(codes)) return "decision_about_something_else";
    if (decision.epoch !== authority.epoch()) return "approval_epoch_stale";
    if (decision.expiresAt <= decision.issuedAt || Date.parse(decision.expiresAt) - Date.parse(decision.issuedAt) > LONGEST_MS) return "approval_lives_too_long";
    return now < decision.issuedAt ? "approval_not_yet_valid" : now >= decision.expiresAt ? "approval_expired" : { principal: signed.principal };
  }
}
