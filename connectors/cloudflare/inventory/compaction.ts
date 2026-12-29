/**
 * Replaces an archive by one that never held what is revoked, without touching the archive in use.
 *
 * 1. `planCompaction` only reads. It counts what stays, is written anew, goes or is blocked, and names nothing.
 * 2. `stageCompaction` makes the plan again from what holds now. If anything differs, it stops. Then it writes a file in
 *    a directory of its own, opens it as a host would, compares it with the archive, and only then gives it its name.
 *
 * Putting the candidate in the place of the archive is up to the host, as is what happens to the old file and its copies.
 * Four guarantees are kept apart: hidden from answers, absent from a new file, absent from the backups, physically
 * destroyed. This module gives the second one. The first comes from `revoke`, and nothing here gives the last two.
 */
import { closeSync, existsSync, fsyncSync, linkSync, lstatSync, openSync, realpathSync, rmSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { HistoryArchive, type ErasureReceipt, type HistoryView } from "./archive.ts";
import { compareText, digestOf } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import type { Revocation, Subject } from "./history.ts";
import { freeze, type Snapshot } from "./snapshot.ts";
import type { Integration, Ref } from "./types.ts";

export const PLAN = "gefi.cloudflare.archive-compaction-plan.draft1";
export const RECEIPT = "gefi.cloudflare.archive-compaction.draft1";

export interface Hold {
  readonly subject: Subject;
  /** Null: until somebody lifts it. */
  readonly until: string | null;
}

/** What the host decides, read from its own records and not from the archive. All of it is required. */
export interface Authority {
  /** Revision of the scope under which the host reads the estate. */
  readonly scopeRevision: string;
  readonly retention: { readonly revision: string; readonly holds: readonly Hold[] };
  /** Every revocation in force. */
  readonly floor: readonly Revocation[];
  /** Digests or chain values of versions that unfinished work still refers to, such as a plan that waits for approval. */
  readonly checkpoints: readonly string[];
}

export type Blocker = "retention_hold" | "checkpoint" | "part_without_account";
type Action = "keep" | "rewrite" | "remove" | "blocked";
export interface CompactionPlan {
  readonly contract: typeof PLAN;
  readonly integration: Integration | null;
  readonly at: string;
  /** Head of the archive the plan is for. */
  readonly source: string;
  readonly scope: string;
  readonly retention: string;
  readonly floor: string;
  readonly state: "ready" | "blocked" | "nothing_to_do";
  /** For each action the number of stored parts and one digest over all of them, so that a change shows and no name does. */
  readonly parts: Readonly<Record<Action, { readonly count: number; readonly commitment: string }>>;
  readonly versions: number;
  readonly subjects: number;
  readonly resources: number;
  readonly blockers: readonly { readonly reason: Blocker; readonly count: number }[];
  readonly digest: string;
}

export interface CompactionReceipt {
  readonly contract: typeof RECEIPT;
  readonly integration: Integration | null;
  readonly plan: string;
  readonly from: string;
  readonly head: string;
  readonly erasures: readonly ErasureReceipt[];
  readonly compared: { readonly versions: number; readonly resources: number; readonly edges: number; readonly answers: number };
  readonly bytes: { readonly before: number; readonly after: number };
  /** Steps that remain with the host. */
  readonly not_done: readonly ["put the candidate in the place of the archive", "delete the old file, its journal files, copies and backups", "destroy data on the medium"];
}

export function planCompaction(archive: HistoryArchive, authority: Authority, at: string): CompactionPlan {
  return survey(archive, authority, at).plan;
}

interface Survey {
  readonly plan: CompactionPlan;
  readonly subjects: readonly Subject[];
  readonly covered: ReadonlySet<Ref>;
  readonly keep: readonly string[];
  readonly drop: readonly string[];
}

function survey(archive: HistoryArchive, authority: Authority, at: string): Survey {
  const { scopeRevision, retention, floor, checkpoints } = checked(authority);
  const now = moment(at);
  const { history } = archive;
  const known = new Map(history.revocations.map((item) => [keyOf(item.subject), moment(item.at)]));
  const required = new Map(floor.map((item) => [keyOf(item.subject), moment(item.at)]));
  if (required.size !== floor.length) throw new InventoryError("invalid", "the floor names one subject more than once");
  if ([...required].some(([key, at]) => known.get(key) !== at)) throw new InventoryError("conflict", "a revocation in force differs from the archive; open it with the current floor first");
  // Without it a backup that is restored later would show again what this run removes.
  if ([...known.keys()].some((key) => !required.has(key))) throw new InventoryError("conflict", "the archive holds a revocation that the floor lacks");

  const all = floor.map(({ subject }) => ({ subject, covered: history.coveredBy(subject) }));
  const gone = new Set(floor.flatMap(({ subject }) => ("account" in subject ? [subject.account] : [])));
  const covered = new Set(all.flatMap((item) => [...item.covered]));
  const active = retention.holds.filter(({ until }) => until === null || moment(until) > now);
  const held = new Set<Ref>();
  for (const { subject } of active) for (const ref of history.coveredBy(subject)) if (covered.has(ref)) held.add(ref);
  // An account can be held for its reads alone.
  const accounts = new Set(active.flatMap(({ subject }) => ("account" in subject && gone.has(subject.account) ? [subject.account] : [])));
  const waits = history.versions.filter((version) => checkpoints.includes(version.digest) || checkpoints.includes(version.chain)).length;

  const uses = archive.partsNaming(covered);
  const parts: Record<Action, string[]> = { keep: [], rewrite: [], remove: [], blocked: [] };
  let nameless = 0;
  for (const { digest, account, named } of uses) {
    if (account === null) nameless += 1;
    const whole = account !== null && gone.has(account);
    if (!whole && named.size === 0 && account !== null) parts.keep.push(digest);
    else if (account === null || waits > 0 || accounts.has(account) || [...named].some((ref) => held.has(ref))) parts.blocked.push(digest);
    else parts[whole ? "remove" : "rewrite"].push(digest);
  }
  const blockers = ([["retention_hold", Math.max(held.size, accounts.size)], ["checkpoint", parts.blocked.length > 0 ? waits : 0], ["part_without_account", nameless]] as const).filter(([, count]) => count > 0).map(([reason, count]) => ({ reason, count }));
  // One held part blocks the run: an archive in which half of a decision was carried out would look finished.
  const state = parts.blocked.length > 0 ? "blocked" : parts.rewrite.length + parts.remove.length > 0 ? "ready" : "nothing_to_do";
  const body = {
    contract: PLAN, integration: history.integration, at, source: archive.head, scope: digestOf(scopeRevision), retention: digestOf([retention.revision, sorted(retention.holds)]), floor: digestOf(sorted(floor)), state,
    parts: Object.fromEntries(Object.entries(parts).map(([action, list]) => [action, { count: list.length, commitment: digestOf([action, archive.head, list]) }])) as CompactionPlan["parts"],
    versions: history.versions.length, subjects: floor.length, resources: covered.size, blockers,
  } as const;
  return {
    plan: freeze<CompactionPlan>({ ...body, digest: digestOf(body) }), covered, keep: parts.keep, drop: [...parts.rewrite, ...parts.remove],
    // A subject the archive never saw needs no receipt. An account can also have only reads and no resource.
    subjects: all.filter(({ subject, covered: own }) => own.size > 0 || ("account" in subject && uses.some((part) => part.account === subject.account))).map((item) => item.subject),
  };
}

export interface StageOptions {
  /** An existing directory for this purpose only, which nobody else can read. */
  readonly directory: string;
  /** Where the decision is written down, such as a ticket. */
  readonly basis: string;
  /** Asked at the start and again before the candidate gets its name. */
  readonly authority: () => Authority;
  readonly owners?: readonly string[];
}

export function stageCompaction(archive: HistoryArchive, plan: CompactionPlan, options: StageOptions): { readonly path: string; readonly receipt: CompactionReceipt } {
  const { directory, basis, authority } = options;
  const found = survey(archive, authority(), plan.at);
  if (found.plan.digest !== plan.digest) throw new InventoryError("stale", "the archive or a decision changed after the plan was made");
  if (found.plan.state !== "ready") throw new InventoryError("conflict", found.plan.state === "blocked" ? "a hold, a checkpoint or an unclear part blocks this plan" : "there is nothing to remove");
  own(directory, archive.path);
  const path = join(directory, `${plan.digest}.sqlite`);
  if (existsSync(path)) throw new InventoryError("conflict", "this plan was carried out already");
  const partial = `${path}.partial`;
  // What a killed run left. The archive is locked by this process, so no other run writes it now.
  discard(partial);
  try {
    const { receipts, head } = archive.eraseAllInto(partial, found.subjects, { at: plan.at, basis, ...(options.owners === undefined ? {} : { owners: options.owners }) });
    const candidate = new HistoryArchive(partial, { maxAgeMs: archive.history.maxAgeMs, expectedHead: head, floor: authority().floor });
    let compared: CompactionReceipt["compared"];
    try {
      if (candidate.head !== head) throw new InventoryError("stale", "a revocation came while the candidate was written");
      compared = compare(archive, candidate, found);
    } finally {
      candidate.close();
    }
    if (survey(archive, authority(), plan.at).plan.digest !== plan.digest) throw new InventoryError("stale", "a decision changed while the candidate was written");
    const receipt = freeze<CompactionReceipt>({
      contract: RECEIPT, integration: plan.integration, plan: plan.digest, from: plan.source, head, erasures: receipts, compared, bytes: { before: statSync(archive.path).size, after: statSync(partial).size },
      not_done: ["put the candidate in the place of the archive", "delete the old file, its journal files, copies and backups", "destroy data on the medium"],
    });
    flush(partial);
    // Unlike a rename, a link never replaces a file.
    linkSync(partial, path);
    flush(directory);
    return { path, receipt };
  } finally {
    discard(partial);
  }
}

/** Checks the candidate from its own content. It uses none of the code that wrote it. */
function compare(archive: HistoryArchive, candidate: HistoryArchive, { covered, keep, drop }: Survey): CompactionReceipt["compared"] {
  const differs = (what: string): never => {
    throw new InventoryError("conflict", `the candidate differs from the archive in ${what}`);
  };
  const stored = new Set(candidate.partsNaming(covered).map((part) => (part.named.size > 0 ? differs("what it should have left out") : part.digest)));
  if (keep.some((digest) => !stored.has(digest)) || drop.some((digest) => stored.has(digest))) differs("the parts it keeps");
  const [before, after] = [archive.history, candidate.history];
  const [beforeVersions, afterVersions] = [before.versions, after.versions];
  if (beforeVersions.length !== afterVersions.length || beforeVersions.some((version, index) => version.createdAt !== afterVersions[index]?.createdAt)) differs("its versions");

  const refs = new Set<Ref>();
  let [resources, edges] = [0, 0];
  const copies = candidate.snapshots()[Symbol.iterator]();
  for (const old of archive.snapshots()) {
    const copy = copies.next().value as Snapshot;
    const [left, right] = [digests(old, covered), digests(copy, covered)];
    for (const name of ["nodes", "edges", "cells", "gaps", "rest"] as const) {
      // An account that is gone takes its reads along. The rest has to be there, and nothing new.
      if ([...right[name]].some((item) => !left[name].has(item)) || (name !== "cells" && name !== "gaps" && name !== "rest" && left[name].size !== right[name].size)) differs(name);
    }
    if ([...left.unresolved].some((item) => !right.unresolved.has(item)) || copy.unresolved.some((item) => !left.unresolved.has(digestOf(item)) && item.status !== "hidden")) differs("its open references");
    const accounts = new Set(copy.accounts.map((item) => item.alias));
    for (const name of ["cells", "gaps"] as const) if (old[name].some((item) => accounts.has(item.account) && !covered.has(("parent" in item ? item.parent : item.subject) ?? "") && !right[name].has(digestOf(item)))) differs(name);
    for (const node of copy.nodes) refs.add(node.ref);
    resources += right.nodes.size;
    edges += right.edges.size;
  }
  // Without versions there are no refs either.
  const last = beforeVersions.at(-1)?.createdAt ?? "";
  for (const ref of refs) if (digestOf(before.eventsOf(ref, last)) !== digestOf(after.eventsOf(ref, last))) differs("its history of changes");
  // One version after the other, because a history keeps only a few of them unpacked.
  for (const { createdAt } of beforeVersions) for (const ref of refs) if (state(before, ref, createdAt) !== state(after, ref, createdAt)) differs("its answers");
  return { versions: afterVersions.length, resources, edges, answers: refs.size * (1 + beforeVersions.length) };
}

function digests(snapshot: Snapshot, covered: ReadonlySet<Ref>): Record<"nodes" | "edges" | "unresolved" | "cells" | "gaps" | "rest", ReadonlySet<string>> {
  const { digest: _digest, contentDigest: _content, nodes, edges, unresolved, cells, gaps, accounts, ...rest } = snapshot;
  const set = (items: readonly unknown[]): ReadonlySet<string> => new Set(items.map(digestOf));
  return {
    nodes: set(nodes.filter((item) => !covered.has(item.ref))), edges: set(edges.filter((item) => !covered.has(item.from) && !covered.has(item.to))),
    unresolved: set(unresolved.filter((item) => !covered.has(item.from))), cells: set(cells), gaps: set(gaps), rest: set([rest, ...accounts]),
  };
}

/** An answer without the names of the snapshots, which differ because their content does. */
function state(history: HistoryView, ref: Ref, at: string): string {
  const { basis: _basis, ...found } = history.stateAt(ref, at);
  return found.status === "present" ? `${found.status}|${found.node.revision}|${found.observedAt}|${found.expired}` : digestOf(found);
}

function checked(authority: Authority): Authority {
  const { scopeRevision, retention, floor, checkpoints } = (authority ?? {}) as Partial<Authority>;
  if (typeof scopeRevision !== "string" || scopeRevision === "" || typeof retention?.revision !== "string" || retention.revision === "" || !Array.isArray(retention.holds) || !Array.isArray(floor) || !Array.isArray(checkpoints)) {
    throw new InventoryError("denied", "a plan needs the scope, the retention policy, the revocations in force and the open checkpoints");
  }
  for (const { at } of floor as readonly Revocation[]) moment(at);
  return { scopeRevision, retention, floor, checkpoints };
}

function moment(at: string): number {
  const value = Date.parse(at);
  if (Number.isNaN(value)) throw new InventoryError("invalid", "a time cannot be read");
  return value;
}

function own(directory: string, source: string): void {
  const found = existsSync(directory) ? lstatSync(directory) : undefined;
  if (found?.isDirectory() !== true || (found.mode & 0o077) !== 0) throw new InventoryError("invalid", "the candidate needs an existing directory that only the host can read");
  if (source === ":memory:" || realpathSync(directory) === realpathSync(dirname(source))) throw new InventoryError("invalid", "the candidate must not be written next to the archive");
}

function flush(path: string): void {
  const file = openSync(path, "r");
  try {
    fsyncSync(file);
  } finally {
    closeSync(file);
  }
}

function discard(partial: string): void {
  for (const end of ["", "-journal", "-wal", "-shm"]) rmSync(partial + end, { force: true });
}

const keyOf = (subject: Subject): string => ("ref" in subject ? `ref|${subject.ref}` : `account|${subject.account}`);
const sorted = <T extends { readonly subject: Subject }>(items: readonly T[]): readonly T[] => [...items].sort((a, b) => compareText(keyOf(a.subject), keyOf(b.subject)));
