/**
 * What the estate looked like at an earlier time, as far as it was observed then.
 *
 * Three rules keep later knowledge out of earlier answers:
 * - a question about a time is answered from the newest snapshot of that time or before. With none, the answer is
 *   `not_recorded`, never the first snapshot that came later;
 * - a scan that failed to show a resource leaves it `unknown`. It becomes `absent` only when a complete read proves it;
 * - access is judged now. What is revoked today is not shown, not even for a time when it was allowed.
 */
import { compareText, digestOf } from "./canonical.ts";
import { card, type Card } from "./card.ts";
import { compareSnapshots, type Drift, type EdgeChange, type NodeChange } from "./drift.ts";
import { InventoryError } from "./errors.ts";
import { ResourceGraph, isDependency, type Direction, type Visit } from "./graph.ts";
import { edgeKey } from "./identity.ts";
import { evidence, type MissingEvidence } from "./impact.ts";
import { verifySnapshot, type Snapshot } from "./snapshot.ts";
import type { EdgeKind, Ref, ResourceKind, ResourceNode } from "./types.ts";

/** Where the host keeps snapshots. The history holds only the index over them, which it can rebuild. */
export interface SnapshotStore {
  put(snapshot: Snapshot): void;
  get(digest: string): Snapshot | undefined;
}
export class MemoryStore implements SnapshotStore {
  readonly #kept = new Map<string, Snapshot>();
  put(snapshot: Snapshot): void {
    this.#kept.set(snapshot.digest, snapshot);
  }
  get(digest: string): Snapshot | undefined {
    return this.#kept.get(digest);
  }
}

export interface Version {
  readonly number: number;
  readonly digest: string;
  readonly contentDigest: string;
  readonly createdAt: string;
  /** Digest over this version and all before it. A replaced or missing version changes every later one. */
  readonly chain: string;
}

/**
 * - `added`, `removed`: proven by complete reads on both sides.
 * - `discovered`: seen now, and the read before could not have shown it.
 * - `lost`: not seen, and nothing proves that it is gone.
 * - `seen_again`: found after it was lost. `fields` lists what changed meanwhile.
 */
export type ResourceEventKind = "recorded" | "added" | "discovered" | "changed" | "removed" | "lost" | "seen_again";
export interface ResourceEvent {
  readonly version: number;
  readonly event: ResourceEventKind;
  readonly resource: { readonly ref: Ref; readonly kind: ResourceKind; readonly label: string; readonly account: string };
  readonly fields: NodeChange["fields"];
  /** The change happened after the first time and no later than the second. Null: before the history began. */
  readonly after: string | null;
  readonly by: string;
}
export interface DependencyEvent {
  readonly version: number;
  readonly from: Ref;
  readonly kind: EdgeKind;
  readonly to: Ref;
  readonly event: "recorded" | Exclude<EdgeChange["change"], "unknown"> | "lost" | "seen_again";
}

export type Subject = { readonly account: string } | { readonly ref: Ref };

export interface HistoryOptions {
  readonly store: SnapshotStore;
  /** An observation is evidence for this long. After that an answer still shows it, marked as expired. */
  readonly maxAgeMs: number;
  /** Most versions a caller may keep open at once as indexed graphs. */
  readonly cachedGraphs?: number;
}

export interface Basis {
  readonly version: number;
  readonly snapshot: string;
  readonly createdAt: string;
}
export type StateAt =
  | { readonly status: "present"; readonly node: ResourceNode; readonly observedAt: string; readonly expired: boolean; readonly basis: Basis }
  /** `lastSeen` is from an earlier snapshot. It is a memory, not the state at the time asked about. */
  | { readonly status: "unknown"; readonly lastSeen: { readonly observedAt: string; readonly revision: string; readonly version: number }; readonly basis: Basis }
  | { readonly status: "absent"; readonly basis: Basis }
  | { readonly status: "not_recorded"; readonly basis: Basis | null };

export interface DependencyAnswer {
  readonly basis: Basis;
  readonly resources: readonly { readonly resource: Card; readonly depth: number; readonly path: readonly EdgeKind[] }[];
  /** False when a read was incomplete, an observation expired or something was withheld. */
  readonly complete: boolean;
  readonly expired: boolean;
  readonly withheld: boolean;
  /** Why more could exist than is listed. */
  readonly missingEvidence: readonly MissingEvidence[];
}

interface Pending {
  /** Last version in which the resource or edge was read in full. */
  readonly version: number;
  readonly lost: boolean;
}
type State = "present" | "unknown" | "absent";
interface Loaded {
  readonly graph: ResourceGraph;
  readonly observedAt: ReadonlyMap<string, string>;
  /** Lower-case label and node, in label order. */
  readonly labels: readonly (readonly [string, ResourceNode])[];
}

export class History {
  readonly #options: HistoryOptions;
  readonly #versions: Version[] = [];
  readonly #states = new Map<Ref, { version: number; state: State }[]>();
  readonly #events = new Map<Ref, ResourceEvent[]>();
  readonly #links = new Map<Ref, DependencyEvent[]>();
  readonly #pending = new Map<Ref, Pending>();
  readonly #pendingLinks = new Map<string, Pending>();
  readonly #decisions = new Map<string, { at: number; revoked: boolean }>();
  readonly #loaded = new Map<string, Loaded>();

  constructor(options: HistoryOptions) {
    this.#options = options;
  }

  get versions(): readonly Version[] {
    return this.#versions;
  }

  append(input: Snapshot): Version {
    // The store may be shared, so a damaged or edited snapshot is refused before anything points at it.
    const next = verifySnapshot(input);
    const last = this.#versions.at(-1);
    const head = last === undefined ? undefined : this.#snapshot(last.digest);
    if (last !== undefined && !(time(next.createdAt) > time(last.createdAt))) throw new InventoryError("stale", "a version must be newer than the one before it");
    if (next.cells.some((cell) => time(cell.observedAt) > time(next.createdAt))) throw new InventoryError("invalid", "an observation is newer than its snapshot");
    if (head !== undefined && (head.project !== next.project || head.plane !== next.plane || head.integration !== next.integration)) throw new InventoryError("conflict", "the snapshot belongs to another history");
    const number = this.#versions.length + 1;
    const version: Version = { number, digest: next.digest, contentDigest: next.contentDigest, createdAt: next.createdAt, chain: digestOf([last?.chain ?? null, number, next.digest]) };
    this.#options.store.put(next);
    if (head === undefined) this.#begin(next, number);
    else this.#compare(next, number, last as Version);
    this.#versions.push(version);
    return version;
  }

  /** Newest version at that time. Null when the history had not begun, or had not reached the project yet. */
  versionAt(at: string): Version | null {
    const wanted = time(at);
    let [low, high] = [0, this.#versions.length];
    while (low < high) {
      const middle = (low + high) >> 1;
      if (time((this.#versions[middle] as Version).createdAt) <= wanted) low = middle + 1;
      else high = middle;
    }
    return this.#versions[low - 1] ?? null;
  }

  stateAt(ref: Ref, at: string): StateAt {
    const version = this.versionAt(at);
    if (version === null) return { status: "not_recorded", basis: null };
    const basis = basisOf(version);
    const entry = this.#states.get(ref)?.findLast((item) => item.version <= version.number);
    // A resource first seen later gets the same answer as one that never existed.
    if (entry === undefined || this.#isHidden(ref)) return { status: "not_recorded", basis };
    if (entry.state === "absent") return { status: "absent", basis };
    if (entry.state === "present") {
      const { graph, observedAt } = this.#load(version);
      const node = graph.node(ref) as ResourceNode;
      const seen = observedAt.get(node.cell) ?? node.provenance.observedAt;
      return { status: "present", node, observedAt: seen, expired: this.#isExpired(seen, at), basis };
    }
    const before = this.#versions[entry.version - 2] as Version;
    const { graph, observedAt } = this.#load(before);
    const node = graph.node(ref) as ResourceNode;
    return { status: "unknown", lastSeen: { observedAt: observedAt.get(node.cell) ?? node.provenance.observedAt, revision: node.revision, version: before.number }, basis };
  }

  /** What a resource needed (`out`) or what needed it (`in`) at that time. Null when it was not present then. */
  dependenciesAt(ref: Ref, at: string, direction: Direction, limits: { readonly maxDepth?: number; readonly maxNodes?: number } = {}): DependencyAnswer | null {
    const state = this.stateAt(ref, at);
    if (state.status !== "present") return null;
    const { graph, observedAt } = this.#load(this.versionAt(at) as Version);
    const { visits, withheld, truncated } = graph.traverse(ref, { direction, follow: isDependency, visible: (node) => !this.#isRevoked(node), ...limits });
    const refs = new Set([ref, ...visits.map((visit) => visit.node.ref)]);
    const missing = direction === "in" ? evidence(graph, state.node, visits) : graph.snapshot.unresolved.filter((item) => refs.has(item.from)).map((item): MissingEvidence => {
      const from = graph.node(item.from) as ResourceNode;
      return { kind: item.targetKind, account: from.account, zone: from.zone, reason: item.status, operation: null, subject: item.from };
    });
    const shown = missing.filter((item) => !this.#isRevoked({ ref: item.subject ?? "", account: item.account }));
    const expired = [state.node, ...visits.map((visit) => visit.node)].some((node) => this.#isExpired(observedAt.get(node.cell) ?? node.provenance.observedAt, at));
    return {
      basis: state.basis, expired, withheld, missingEvidence: shown, complete: !expired && !withheld && !truncated && missing.length === 0,
      resources: visits.map((visit: Visit) => ({ resource: card(visit.node), depth: visit.depth, path: visit.path.map((edge) => edge.kind) })),
    };
  }

  /** Label prefix search in the snapshot of that time. Revoked resources are neither shown nor counted. */
  searchAt(prefix: string, at: string, options: { readonly kinds?: readonly ResourceKind[]; readonly limit?: number } = {}): { readonly basis: Basis | null; readonly matches: readonly Card[]; readonly truncated: boolean } {
    const version = this.versionAt(at);
    if (version === null) return { basis: null, matches: [], truncated: false };
    const { labels } = this.#load(version);
    const wanted = prefix.toLowerCase();
    const { limit = 100 } = options;
    let [low, high] = [0, labels.length];
    while (low < high) {
      const middle = (low + high) >> 1;
      if (compareText((labels[middle] as readonly [string, ResourceNode])[0], wanted) < 0) low = middle + 1;
      else high = middle;
    }
    const matches: Card[] = [];
    for (let index = low; index < labels.length; index += 1) {
      const [label, node] = labels[index] as readonly [string, ResourceNode];
      if (!label.startsWith(wanted)) break;
      if (options.kinds?.includes(node.kind) === false || this.#isRevoked(node)) continue;
      if (matches.length === limit) return { basis: basisOf(version), matches, truncated: true };
      matches.push(card(node));
    }
    return { basis: basisOf(version), matches, truncated: false };
  }

  /** Difference between the states known at two times. */
  driftBetween(from: string, to: string): Drift | null {
    const [base, next] = [this.versionAt(from), this.versionAt(to)];
    if (base === null || next === null) return null;
    return this.#withoutRevoked(compareSnapshots(this.#snapshot(base.digest), this.#snapshot(next.digest)));
  }

  /** Events up to a time. Without a limit in time a reader could mistake a later change for one that was known. */
  eventsOf(ref: Ref, until: string): readonly ResourceEvent[] {
    const last = this.versionAt(until)?.number ?? 0;
    return this.#isHidden(ref) ? [] : (this.#events.get(ref) ?? []).filter((event) => event.version <= last);
  }

  dependencyEventsOf(ref: Ref, until: string): readonly DependencyEvent[] {
    const last = this.versionAt(until)?.number ?? 0;
    return this.#isHidden(ref) ? [] : (this.#links.get(ref) ?? []).filter((event) => event.version <= last && !this.#isHidden(event.from) && !this.#isHidden(event.to));
  }

  /** How many different configurations were recorded up to a time. The revision number that a plan compares. */
  revisionOf(ref: Ref, until: string): number | null {
    const state = this.stateAt(ref, until);
    if (state.status !== "present") return null;
    return this.eventsOf(ref, until).filter((item) => item.event === "recorded" || item.event === "added" || item.event === "discovered" || item.event === "changed" || (item.event === "seen_again" && item.fields.length > 0)).length;
  }

  /** Takes effect at once and for every time. The stored snapshots stay with the host, which decides on erasure. */
  revoke(subject: Subject, at: string): void {
    this.#decide(subject, at, true);
  }

  /** Needs a decision that is newer than the revocation. */
  restore(subject: Subject, at: string): void {
    this.#decide(subject, at, false);
  }

  #decide(subject: Subject, at: string, revoked: boolean): void {
    const key = "ref" in subject ? `ref|${subject.ref}` : `account|${subject.account}`;
    const moment = time(at);
    const known = this.#decisions.get(key);
    // An older decision that arrives late changes nothing. At the same time the revocation wins.
    if (known !== undefined && (moment < known.at || (moment === known.at && !revoked))) return;
    this.#decisions.set(key, { at: moment, revoked });
  }

  #isRevoked(node: Pick<ResourceNode, "ref" | "account">): boolean {
    if (this.#decisions.size === 0) return false;
    return this.#decisions.get(`ref|${node.ref}`)?.revoked === true || this.#decisions.get(`account|${node.account}`)?.revoked === true;
  }

  #isHidden(ref: Ref): boolean {
    const account = this.#events.get(ref)?.[0]?.resource.account;
    return account !== undefined && this.#isRevoked({ ref, account });
  }

  #withoutRevoked(drift: Drift): Drift {
    if (this.#decisions.size === 0) return drift;
    const shown = <T extends Pick<ResourceNode, "ref" | "account">>(items: readonly T[]): readonly T[] => items.filter((item) => !this.#isRevoked(item));
    return {
      ...drift, added: shown(drift.added), discovered: shown(drift.discovered), changed: shown(drift.changed), removed: shown(drift.removed), unknown: shown(drift.unknown), unverified: shown(drift.unverified),
      edges: drift.edges.filter((edge) => !this.#isHidden(edge.from) && !this.#isHidden(edge.to)),
      // The count of unchanged resources would tell how many are hidden.
      unchanged: 0, conclusive: false,
    };
  }

  #isExpired(observedAt: string, at: string): boolean {
    return !(time(at) - time(observedAt) <= this.#options.maxAgeMs);
  }

  #begin(next: Snapshot, version: number): void {
    const seen = cellTimes(next);
    for (const node of next.nodes) this.#record(node, version, "recorded", [], null, seen.get(node.cell) ?? next.createdAt);
    for (const edge of next.edges) this.#recordLink(edge, version, "recorded");
  }

  #compare(next: Snapshot, version: number, head: Version): void {
    const seenNow = cellTimes(next);
    const nodes = new Map(next.nodes.map((node) => [node.ref, node]));
    const drifts = new Map<number, ReturnType<typeof changesOf>>();
    /** Changes since a version. Usually that is the last one. An item that was not read since is compared with older ones. */
    const since = (number: number): ReturnType<typeof changesOf> => {
      let found = drifts.get(number);
      if (found === undefined) {
        const base = this.#snapshot((this.#versions[number - 1] as Version).digest);
        drifts.set(number, (found = changesOf(base, compareSnapshots(base, next))));
      }
      return found;
    };
    for (const ref of new Set([...since(head.number).nodes.keys(), ...this.#pending.keys()])) {
      const pending = this.#pending.get(ref);
      const base = pending?.version ?? head.number;
      const change = since(base).nodes.get(ref);
      const after = since(base).observedAt(ref) ?? null;
      this.#pending.delete(ref);
      const node = nodes.get(ref);
      const by = node === undefined ? next.createdAt : (seenNow.get(node.cell) ?? next.createdAt);
      if (change?.event === "lost") {
        this.#pending.set(ref, { version: base, lost: true });
        if (pending?.lost !== true) this.#record(change.node, version, "lost", [], after, by);
        continue;
      }
      if (change?.partly === true) this.#pending.set(ref, { version: base, lost: false });
      const fields = pending === undefined ? (change?.fields ?? []) : this.#news(ref, base, change?.fields ?? []);
      if (change?.event === "changed" && fields.length === 0 && pending?.lost !== true) continue;
      if (pending?.lost === true && node !== undefined) this.#record(node, version, "seen_again", fields, after, by);
      else if (change?.event !== undefined) this.#record(change.node, version, change.event, fields, after, by);
    }
    for (const key of new Set([...since(head.number).edges.keys(), ...this.#pendingLinks.keys()])) {
      const pending = this.#pendingLinks.get(key);
      const base = pending?.version ?? head.number;
      const change = since(base).edges.get(key);
      this.#pendingLinks.delete(key);
      if (change?.change === "unknown") {
        this.#pendingLinks.set(key, { version: base, lost: true });
        if (pending === undefined) this.#recordLink(change, version, "lost");
      } else if (change === undefined) {
        const [from, kind, to] = key.split("|") as [Ref, EdgeKind, Ref];
        this.#recordLink({ from, kind, to }, version, "seen_again");
      } else this.#recordLink(change, version, change.change);
    }
  }

  /** After a partial read an item is compared with an older version, which would report a known change again. */
  #news(ref: Ref, since: number, fields: NodeChange["fields"]): NodeChange["fields"] {
    const known = new Map((this.#events.get(ref) ?? []).filter((item) => item.version > since).flatMap((item) => item.fields.map((field) => [field.field, digestOf(field.after)] as const)));
    return fields.filter((field) => known.get(field.field) !== digestOf(field.after));
  }

  #record(node: Pick<ResourceNode, "ref" | "kind" | "label" | "account">, version: number, event: ResourceEventKind, fields: NodeChange["fields"], after: string | null, by: string): void {
    const { ref, kind, label, account } = node;
    push(this.#events, ref, { version, event, resource: { ref, kind, label, account }, fields, after, by });
    const state: State = event === "removed" ? "absent" : event === "lost" ? "unknown" : "present";
    if (this.#states.get(ref)?.at(-1)?.state !== state) push(this.#states, ref, { version, state });
  }

  #recordLink({ from, kind, to }: Pick<DependencyEvent, "from" | "kind" | "to">, version: number, event: DependencyEvent["event"]): void {
    const entry: DependencyEvent = { version, from, kind, to, event };
    push(this.#links, from, entry);
    if (to !== from) push(this.#links, to, entry);
  }

  #snapshot(digest: string): Snapshot {
    const found = this.#options.store.get(digest);
    if (found === undefined || found.digest !== digest) throw new InventoryError("unavailable", "a recorded snapshot is missing from the store");
    return found;
  }

  #load(version: Version): Loaded {
    let loaded = this.#loaded.get(version.digest);
    if (loaded === undefined) {
      const snapshot = this.#snapshot(version.digest);
      loaded = {
        graph: new ResourceGraph(snapshot), observedAt: cellTimes(snapshot),
        labels: snapshot.nodes.map((node) => [node.label.toLowerCase(), node] as const).sort(([a, x], [b, y]) => compareText(a, b) || compareText(x.ref, y.ref)),
      };
    } else this.#loaded.delete(version.digest);
    // Kept in order of use. A graph of a large estate is much bigger than the index.
    this.#loaded.set(version.digest, loaded);
    for (const digest of this.#loaded.keys()) {
      if (this.#loaded.size <= (this.#options.cachedGraphs ?? 4)) break;
      this.#loaded.delete(digest);
    }
    return loaded;
  }
}

/** Who answers for a resource. Cloudflare has no such field, so the host keeps it with a source. */
export interface OwnershipRecord {
  /** Resource key or ref, whichever the host uses throughout. */
  readonly resource: string;
  readonly owner: string;
  readonly validFrom: string;
  readonly recordedAt: string;
  /** Where it is written down, such as a pull request or a register entry. */
  readonly basis: string;
}

/** Append-only. A correction is a new record, so an old answer can be repeated with what was known then. */
export class Ownership {
  readonly #records = new Map<string, OwnershipRecord[]>();
  #latest = Number.NEGATIVE_INFINITY;

  record(entry: OwnershipRecord): void {
    if ([entry.resource, entry.owner, entry.basis].some((text) => text.trim() === "")) throw new InventoryError("invalid", "an ownership record needs a resource, an owner and a basis");
    const at = time(entry.recordedAt);
    time(entry.validFrom);
    if (at < this.#latest) throw new InventoryError("stale", "ownership records must arrive in the order they were made");
    this.#latest = at;
    push(this.#records, entry.resource, { ...entry });
  }

  /** The owner at one time, as known at another. Null when nobody was on record. */
  ownerAt(resource: string, at: string, knownAt: string = at): OwnershipRecord | null {
    const known = (this.#records.get(resource) ?? []).filter((entry) => time(entry.recordedAt) <= time(knownAt) && time(entry.validFrom) <= time(at));
    // Among records for the same start the newest corrects the others.
    return known.reduce<OwnershipRecord | null>((best, entry) => (best === null || time(entry.validFrom) >= time(best.validFrom) ? entry : best), null);
  }

  changesOf(resource: string, knownAt: string): readonly OwnershipRecord[] {
    return (this.#records.get(resource) ?? []).filter((entry) => time(entry.recordedAt) <= time(knownAt));
  }
}

interface Change {
  readonly node: Pick<ResourceNode, "ref" | "kind" | "label" | "account">;
  readonly event: Exclude<ResourceEventKind, "recorded" | "seen_again"> | undefined;
  readonly fields: NodeChange["fields"];
  /** Some fields could not be compared, so the older version stays the reference. */
  readonly partly: boolean;
}

function changesOf(base: Snapshot, drift: Drift): { readonly nodes: ReadonlyMap<Ref, Change>; readonly edges: ReadonlyMap<string, EdgeChange>; observedAt(ref: Ref): string | undefined } {
  const nodes = new Map<Ref, Change>();
  const partial = new Set(drift.unverified.map((node) => node.ref));
  for (const node of drift.unverified) nodes.set(node.ref, { node, event: undefined, fields: [], partly: true });
  for (const node of drift.changed) nodes.set(node.ref, { node, event: "changed", fields: node.fields, partly: partial.has(node.ref) });
  for (const [event, items] of [["added", drift.added], ["discovered", drift.discovered], ["removed", drift.removed], ["lost", drift.unknown]] as const) {
    for (const node of items) nodes.set(node.ref, { node, event, fields: [], partly: false });
  }
  const times = cellTimes(base);
  const cells = new Map(base.nodes.map((node) => [node.ref, node.cell]));
  return { nodes, edges: new Map(drift.edges.map((edge) => [edgeKey(edge), edge])), observedAt: (ref) => times.get(cells.get(ref) ?? "") ?? (cells.has(ref) ? base.createdAt : undefined) };
}

function cellTimes(snapshot: Snapshot): ReadonlyMap<string, string> {
  return new Map(snapshot.cells.map((cell) => [cell.id, cell.observedAt]));
}

function basisOf({ number, digest, createdAt }: Version): Basis {
  return { version: number, snapshot: digest, createdAt };
}

function time(text: string): number {
  // Date.parse alone also takes local times and free text, whose meaning depends on the host.
  const value = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?Z$/u.test(text) ? Date.parse(text) : Number.NaN;
  if (Number.isNaN(value)) throw new InventoryError("invalid", "a time must be an ISO 8601 time in UTC");
  return value;
}

function push<K, V>(map: Map<K, V[]>, key: K, value: V): void {
  const items = map.get(key);
  if (items === undefined) map.set(key, [value]);
  else items.push(value);
}
