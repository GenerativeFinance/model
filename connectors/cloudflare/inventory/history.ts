/**
 * What the estate looked like at an earlier time, as far as it was observed then.
 *
 * Three rules keep later knowledge out of earlier answers:
 * - a question about a time is answered from the newest snapshot of that time or before. With none, the answer is
 *   `not_recorded`, never the first snapshot that came later;
 * - a scan that failed to show a resource leaves it `unknown`. It becomes `absent` only when a complete read proves it;
 * - access is judged now. What is revoked today is not shown, not even for a time when it was allowed.
 */
import { canonicalJson, compareText, digestOf } from "./canonical.ts";
import { card, type Card } from "./card.ts";
import { compareSnapshots, isBlank, unreadFields, type Drift, type EdgeChange, type NodeChange } from "./drift.ts";
import { InventoryError } from "./errors.ts";
import { ResourceGraph, isDependency, type Direction, type Visit } from "./graph.ts";
import { edgeKey } from "./identity.ts";
import { evidence, type MissingEvidence } from "./impact.ts";
import { pictureOf, type Picture, type PictureOptions } from "./infrastructure.ts";
import { observeServing, type Serving } from "./serving.ts";
import { freeze, graphProblems, verifySnapshot, type Snapshot } from "./snapshot.ts";
import { EDGE_RULES, type AttrValue, type CoverageCell, type EdgeKind, type Integration, type Ref, type ResourceKind, type ResourceNode } from "./types.ts";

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

export interface ServingChange {
  readonly version: number;
  /** `went_back`: an older version than before, as after a rollback. `known_again`: the same as before a time without a certain reading. */
  readonly change: "recorded" | "moved" | "went_back" | "split" | "not_known" | "known_again";
  /** Empty: not known. */
  readonly active: Serving["active"];
  readonly after: string | null;
  readonly by: string;
}

export type Subject = { readonly account: string } | { readonly ref: Ref };

export interface Revocation {
  readonly subject: Subject;
  readonly at: string;
}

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
  /** Proven by a complete read at `observedAt`. A later read that failed turns it into `unknown`. */
  | { readonly status: "absent"; readonly observedAt: string; readonly expired: boolean; readonly basis: Basis }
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
interface PendingNode extends Pending {
  /** Last value read of each field, and the fields that were never read. */
  readonly known: ReadonlyMap<string, AttrValue>;
  readonly blind: ReadonlySet<string>;
}
/** What a later snapshot has to show again for the resource to stay absent. */
interface Proof {
  readonly cell: string;
  readonly filter: string | undefined;
  readonly parent: Ref | null;
  readonly account: string;
  readonly derived: boolean;
  readonly observedAt: string;
}
interface StateEntry {
  readonly version: number;
  readonly state: "present" | "unknown" | "absent";
  /** Last version that held the resource. */
  readonly seen: number;
  readonly proof: Proof | null;
}
interface Loaded {
  node(ref: Ref): ResourceNode | undefined;
  readonly graph: ResourceGraph;
  readonly observedAt: ReadonlyMap<string, string>;
  readonly cells: ReadonlyMap<string, CoverageCell>;
  /** Lower-case label and node, in label order. */
  readonly labels: readonly (readonly [string, ResourceNode])[];
}

export class History {
  readonly #options: HistoryOptions;
  readonly #versions: Version[] = [];
  readonly #states = new Map<Ref, StateEntry[]>();
  readonly #events = new Map<Ref, ResourceEvent[]>();
  readonly #links = new Map<Ref, DependencyEvent[]>();
  /** What contained a resource in any version. It is hidden together with that. */
  readonly #holders = new Map<Ref, Ref[]>();
  readonly #pending = new Map<Ref, PendingNode>();
  readonly #pendingLinks = new Map<string, Pending>();
  readonly #decisions = new Map<string, { at: number; revoked: boolean }>();
  readonly #loaded = new Map<string, Loaded>();

  constructor(options: HistoryOptions) {
    this.#options = options;
  }

  get versions(): readonly Version[] {
    return [...this.#versions];
  }

  get maxAgeMs(): number {
    return this.#options.maxAgeMs;
  }

  /** How the snapshots were made. All of one history are alike. Null while it is empty. */
  get integration(): Integration | null {
    const last = this.#versions.at(-1);
    return last === undefined ? null : this.#snapshot(last.digest).integration;
  }

  /** The provider's number of a Worker version. Null when it has none or was not present then. */
  numberOf(ref: Ref, at: string): number | null {
    const state = this.stateAt(ref, at);
    const number = state.status === "present" ? state.node.attrs["number"] : null;
    return typeof number === "number" ? number : null;
  }

  append(input: Snapshot): Version {
    // The store may be shared, so a damaged or edited snapshot is refused before anything points at it.
    const next = verifySnapshot(input);
    const last = this.#versions.at(-1);
    const head = last === undefined ? undefined : this.#snapshot(last.digest);
    if (last !== undefined && !(time(next.createdAt) > time(last.createdAt))) throw new InventoryError("stale", "a version must be newer than the one before it");
    if (next.cells.some((cell) => time(cell.observedAt) > time(next.createdAt))) throw new InventoryError("invalid", "an observation is newer than its snapshot");
    if (head !== undefined && (head.project !== next.project || head.plane !== next.plane || head.integration !== next.integration)) throw new InventoryError("conflict", "the snapshot belongs to another history");
    const before = new Map(head?.cells.map((cell) => [cell.id, cell.observedAt]));
    // Two increments from one base would otherwise undo each other, and the second would seem to remove what the first found.
    if (next.cells.some((cell) => time(cell.observedAt) < time(before.get(cell.id) ?? cell.observedAt))) throw new InventoryError("stale", "a part of the snapshot was read before the version it would follow");
    const number = this.#versions.length + 1;
    const version: Version = freeze({ number, digest: next.digest, contentDigest: next.contentDigest, createdAt: next.createdAt, chain: digestOf([last?.chain ?? null, number, next.digest]) });
    this.#options.store.put(next);
    if (head === undefined) this.#begin(next, number);
    else this.#compare(next, number, last as Version);
    this.#versions.push(version);
    const kinds = new Map(next.nodes.map((node) => [node.ref, node.kind]));
    for (const { from, kind, to } of next.edges) {
      if (EDGE_RULES[kind].dependency === "containment" || kind === "has_binding") hold(this.#holders, to, from);
      // The provider names such a namespace after its script.
      else if (kind === "implemented_by" && kinds.get(from) === "durable_object_namespace") hold(this.#holders, from, to);
    }
    return version;
  }

  /** The one project of this history. `append` refuses a snapshot of another. */
  get project(): string | null {
    const last = this.#versions.at(-1);
    return last === undefined ? null : this.#snapshot(last.digest).project;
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
    const absence = entry.state === "absent" ? this.#absence(entry, version) : null;
    if (absence !== null) return { status: "absent", observedAt: absence, expired: this.#isExpired(absence, at), basis };
    if (entry.state === "present") {
      const { node: find, observedAt } = this.#load(version);
      const node = find(ref) as ResourceNode;
      const seen = observedAt.get(node.cell) ?? node.provenance.observedAt;
      return { status: "present", node, observedAt: seen, expired: this.#isExpired(seen, at), basis };
    }
    const before = this.#versions[entry.seen - 1] as Version;
    const { node: find, observedAt } = this.#load(before);
    const node = find(ref) as ResourceNode;
    return { status: "unknown", lastSeen: { observedAt: observedAt.get(node.cell) ?? node.provenance.observedAt, revision: node.revision, version: before.number }, basis };
  }

  /** When a version showed again that a removed resource is gone. Null when it did not. */
  #absence({ version: removed, proof }: StateEntry, version: Version): string | null {
    const { cell: id, filter, parent, account, derived, observedAt } = proof as Proof;
    if (version.number === removed) return observedAt;
    const { cells } = this.#load(version);
    const read = (cell: CoverageCell): boolean => cell.state === "complete";
    if (derived) {
      const own = [...cells.values()].filter((cell) => cell.account === account);
      return own.length > 0 && own.every(read) ? (own.map((cell) => cell.observedAt).sort(compareText)[0] as string) : null;
    }
    const cell = cells.get(id);
    if (cell !== undefined) return read(cell) && cell.filter === filter ? cell.observedAt : null;
    // Nobody reads the parts of something that is gone.
    const holder = parent === null ? undefined : this.#states.get(parent)?.findLast((item) => item.version <= version.number);
    return holder?.state === "absent" ? this.#absence(holder, version) : null;
  }

  /** What a resource needed (`out`) or what needed it (`in`) at that time. Null when it was not present then. */
  dependenciesAt(ref: Ref, at: string, direction: Direction, limits: { readonly maxDepth?: number; readonly maxNodes?: number } = {}): DependencyAnswer | null {
    const state = this.stateAt(ref, at);
    if (state.status !== "present") return null;
    const { graph, observedAt } = this.#load(this.versionAt(at) as Version);
    const { visits, withheld, truncated } = graph.traverse(ref, { direction, follow: isDependency, visible: (node) => !this.#isRevoked(node), ...limits });
    const reached = [state.node, ...visits.map(({ node }) => node)];
    const missing = direction === "in" ? evidence(graph, state.node, visits) : reached.flatMap((node) =>
      graph.unresolvedFrom(node.ref).map((item): MissingEvidence =>
        ({ kind: item.targetKind, account: node.account, zone: node.zone, reason: item.status, operation: null, subject: node.ref })));
    const shown = missing.filter((item) => !this.#isRevoked({ ref: item.subject ?? "", account: item.account }));
    const expired = reached.some((node) => this.#isExpired(observedAt.get(node.cell) ?? node.provenance.observedAt, at));
    const hidden = withheld || shown.length < missing.length;
    return {
      basis: state.basis, expired, withheld: hidden, missingEvidence: shown, complete: !expired && !hidden && !truncated && missing.length === 0,
      resources: visits.map((visit: Visit) => ({ resource: card(visit.node), depth: visit.depth, path: visit.path.map((edge) => edge.kind) })),
    };
  }

  /** Which code served then, provided the underlying deployment observations can still be used. */
  servingAt(ref: Ref, at: string): Serving | null {
    return this.servingEvidenceAt(ref, at)?.serving ?? null;
  }

  /** The expiry of a serving claim is limited by the oldest observation used by it. */
  servingEvidenceAt(ref: Ref, at: string): { serving: Serving | null; observedAt: string | null; expired: boolean } | null {
    const state = this.stateAt(ref, at);
    if (state.status !== "present") return null;
    const { graph } = this.#load(this.versionAt(at) as Version);
    const finding = observeServing(graph, ref, (node) => !this.#isRevoked(node));
    const { observedAt } = finding;
    if (observedAt === null) return { ...finding, expired: state.expired };
    const oldest = time(observedAt) < time(state.observedAt) ? observedAt : state.observedAt;
    const expired = this.#isExpired(oldest, at);
    return { serving: expired ? null : finding.serving, observedAt: oldest, expired };
  }

  /**
   * Each change in what serves, oldest first, as the scans showed it. Between two scans more can have happened: `after`
   * and `by` say in which time the change lies. A time in which nothing certain was read has an entry with no version.
   */
  servingChanges(ref: Ref, until: string): readonly ServingChange[] {
    if (this.#isHidden(ref)) return [];
    const last = this.versionAt(until)?.number ?? 0;
    const links = this.#links.get(ref) ?? [];
    const deployments = new Set(links.filter((item) => item.kind === "serves_via").map((item) => item.to));
    const touched = [...links, ...[...deployments].flatMap((item) => this.#links.get(item) ?? [])].filter((item) => ["serves_via", "activates", "has_version"].includes(item.kind));
    const numbers = [...new Set([...touched, ...(this.#events.get(ref) ?? [])].map((item) => item.version))].filter((item) => item <= last).sort((a, b) => a - b);
    const found: ServingChange[] = [];
    for (const number of numbers) {
      const { createdAt } = this.#versions[number - 1] as Version;
      const serving = this.servingAt(ref, createdAt);
      const active = serving?.active ?? [];
      const before = found.at(-1);
      const same = before !== undefined && canonicalJson(before.active) === canonicalJson(active);
      if (same || (before === undefined && active.length === 0)) continue;
      const known = found.findLast((item) => item.active.length > 0)?.active;
      const top = (items: readonly { readonly number: number | null }[]): number => Math.max(...items.map((item) => item.number ?? Number.NaN));
      const change = active.length === 0 ? "not_known" : known === undefined ? "recorded" : canonicalJson(known) === canonicalJson(active) ? "known_again" : active.length > 1 ? "split" : top(active) < top(known) ? "went_back" : "moved";
      found.push({ version: number, change, active, after: number === 1 ? null : (this.#versions[number - 2] as Version).createdAt, by: createdAt });
    }
    return found;
  }

  /** The resource and everything around it at that time. Null when it was not present then, or is revoked. */
  pictureAt(ref: Ref, at: string, options: Omit<PictureOptions, "visible"> = {}): (Picture & { readonly basis: Basis; readonly observedAt: string; readonly expired: boolean }) | null {
    const state = this.stateAt(ref, at);
    if (state.status !== "present") return null;
    const { graph } = this.#load(this.versionAt(at) as Version);
    const { basis, observedAt, expired } = state;
    const visible = (node: ResourceNode): boolean => !this.#isRevoked(node);
    const picture = pictureOf(graph, state.node, { ...options, visible });
    const servingEvidence = picture.serving === null ? null : this.servingEvidenceAt(ref, at);
    if (servingEvidence?.expired === true) {
      return { ...picture, serving: null, open: { ...picture.open, serving: ["expired"] }, basis, observedAt, expired: true };
    }
    return { ...picture, basis, observedAt, expired };
  }

  /** Every resource in any version that a decision about `subject` covers: itself and what it contained. */
  coveredBy(subject: Subject): ReadonlySet<Ref> {
    const covered = new Set<Ref>();
    for (const [ref, events] of this.#events) {
      if ("account" in subject ? events[0]?.resource.account === subject.account : this.#chain(ref).has(subject.ref)) covered.add(ref);
    }
    return covered;
  }

  /** Whether a decision in force hides this subject itself. */
  isRevoked(subject: Subject): boolean {
    return this.#decisions.get("ref" in subject ? `ref|${subject.ref}` : `account|${subject.account}`)?.revoked === true;
  }

  /** The revocations in force, in a fixed order. */
  get revocations(): readonly Revocation[] {
    return [...this.#decisions].filter(([, item]) => item.revoked).sort(([a], [b]) => compareText(a, b)).map(([key, item]) => {
      const [kind, ...rest] = key.split("|");
      const name = rest.join("|");
      return { subject: kind === "ref" ? { ref: name } : { account: name }, at: new Date(item.at).toISOString() };
    });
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
    if (time(from) > time(to)) throw new InventoryError("invalid", "the first time must not be after the second");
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

  get #revokes(): boolean {
    for (const { revoked } of this.#decisions.values()) if (revoked) return true;
    return false;
  }

  /** A revocation covers what the resource contains, because names and settings of the parts describe the whole. */
  #isRevoked({ ref, account }: Pick<ResourceNode, "ref" | "account">): boolean {
    if (!this.#revokes) return false;
    if (this.#decisions.get(`account|${account}`)?.revoked === true) return true;
    for (const item of this.#chain(ref)) if (this.#decisions.get(`ref|${item}`)?.revoked === true) return true;
    return false;
  }

  /** The resource and whatever contained it, directly or not, in any version. */
  #chain(ref: Ref): ReadonlySet<Ref> {
    const chain = new Set([ref]);
    for (const item of chain) for (const holder of this.#holders.get(item) ?? []) chain.add(holder);
    return chain;
  }

  #isHidden(ref: Ref): boolean {
    const account = this.#events.get(ref)?.[0]?.resource.account;
    return account !== undefined && this.#isRevoked({ ref, account });
  }

  #withoutRevoked(drift: Drift): Drift {
    if (!this.#revokes) return drift;
    const shown = <T extends Pick<ResourceNode, "ref" | "account">>(items: readonly T[]): readonly T[] => items.filter((item) => !this.#isRevoked(item));
    return {
      ...drift, added: shown(drift.added), discovered: shown(drift.discovered), changed: shown(drift.changed), removed: shown(drift.removed), unknown: shown(drift.unknown), unverified: shown(drift.unverified),
      edges: drift.edges.filter((edge) => !this.#isHidden(edge.from) && !this.#isHidden(edge.to)),
      // The count of unchanged resources would tell how many are hidden.
      unchanged: 0, conclusive: false,
    };
  }

  #isExpired(observedAt: string, at: string): boolean {
    const age = time(at) - time(observedAt);
    return !(age >= 0 && age <= this.#options.maxAgeMs);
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
    const previous = this.#snapshot(head.digest);
    const nodesBefore = new Map(previous.nodes.map((node) => [node.ref, node]));
    const [unreadBefore, unreadNow] = [unreadFields(previous), unreadFields(next)];
    const cellsNow = new Map(next.cells.map((cell) => [cell.id, cell]));
    for (const ref of new Set([...since(head.number).nodes.keys(), ...this.#pending.keys()])) {
      const pending = this.#pending.get(ref);
      const base = pending?.version ?? head.number;
      const change = since(base).nodes.get(ref);
      const after = since(base).observedAt(ref) ?? null;
      this.#pending.delete(ref);
      const old = nodesBefore.get(ref);
      const memory = pending ?? (old === undefined ? null : { known: valuesOf(old), blind: new Set([...valuesOf(old)].filter(([name, value]) => isBlank(value) && unreadBefore(ref, name)).map(([name]) => name)) });
      const node = nodes.get(ref);
      if (node !== undefined) {
        const by = seenNow.get(node.cell) ?? next.createdAt;
        const { fields, partly, ...rest } = memory === null ? { fields: [], partly: false, known: new Map(), blind: new Set<string>() } : news(node, memory, unreadNow);
        if (partly) this.#pending.set(ref, { version: base, lost: false, ...rest });
        if (pending?.lost === true) this.#record(node, version, "seen_again", fields, after, by);
        else if (memory === null) this.#record(node, version, change?.event === "added" ? "added" : "discovered", [], after, by);
        else if (fields.length > 0) this.#record(node, version, "changed", fields, after, by);
      } else if (change?.event === "lost") {
        this.#pending.set(ref, { ...(memory as Pick<PendingNode, "known" | "blind">), version: base, lost: true });
        if (pending?.lost !== true) this.#record(change.node, version, "lost", [], after, next.createdAt);
      } else if (change?.event === "removed") {
        const proof = since(base).proofOf(ref);
        this.#record(change.node, version, "removed", [], after, next.createdAt, { ...proof, observedAt: cellsNow.get(proof.cell)?.observedAt ?? next.createdAt });
      }
    }
    const edges = new Set(next.edges.map(edgeKey));
    for (const key of new Set([...since(head.number).edges.keys(), ...this.#pendingLinks.keys()])) {
      const pending = this.#pendingLinks.get(key);
      const base = pending?.version ?? head.number;
      const change = since(base).edges.get(key);
      this.#pendingLinks.delete(key);
      const [from, kind, to] = key.split("|") as [Ref, EdgeKind, Ref];
      if (change?.change === "unknown") {
        // Still there, only its settings could not be compared, is not lost.
        const lost = !edges.has(key);
        this.#pendingLinks.set(key, { version: base, lost });
        if (lost && pending?.lost !== true) this.#recordLink(change, version, "lost");
        else if (!lost && pending?.lost === true) this.#recordLink(change, version, "seen_again");
      } else if (change !== undefined) this.#recordLink(change, version, change.change);
      else if (pending?.lost === true) this.#recordLink({ from, kind, to }, version, "seen_again");
    }
  }

  #record(node: Pick<ResourceNode, "ref" | "kind" | "label" | "account">, version: number, event: ResourceEventKind, fields: NodeChange["fields"], after: string | null, by: string, proof: Proof | null = null): void {
    const { ref, kind, label, account } = node;
    push(this.#events, ref, freeze({ version, event, resource: { ref, kind, label, account }, fields, after, by }));
    const state = event === "removed" ? "absent" : event === "lost" ? "unknown" : "present";
    const last = this.#states.get(ref)?.at(-1);
    if (last?.state === state) return;
    push(this.#states, ref, { version, state, seen: state === "present" ? version : last?.state === "present" ? version - 1 : (last?.seen ?? version), proof });
  }

  #recordLink({ from, kind, to }: Pick<DependencyEvent, "from" | "kind" | "to">, version: number, event: DependencyEvent["event"]): void {
    const entry: DependencyEvent = freeze({ version, from, kind, to, event });
    push(this.#links, from, entry);
    if (to !== from) push(this.#links, to, entry);
  }

  #snapshot(digest: string): Snapshot {
    const found = this.#options.store.get(digest);
    if (found === undefined || found.digest !== digest) throw new InventoryError("unavailable", "a recorded snapshot is missing from the store");
    return verifySnapshot(found);
  }

  #load(version: Version): Loaded {
    let loaded = this.#loaded.get(version.digest);
    if (loaded === undefined) {
      const snapshot = this.#snapshot(version.digest);
      const [problem] = graphProblems(snapshot);
      if (problem !== undefined) throw new InventoryError("invalid", `graph is not valid: ${problem}`);
      let graph: ResourceGraph | undefined;
      let byRef: Map<Ref, ResourceNode> | undefined;
      let labels: Loaded["labels"] | undefined;
      let cells: Loaded["cells"] | undefined;
      loaded = {
        node: (ref) => {
          if (graph !== undefined) return graph.node(ref);
          if (byRef === undefined) {
            byRef = new Map();
            for (const node of snapshot.nodes) byRef.set(node.ref, node);
          }
          return byRef.get(ref);
        },
        get graph() {
          graph ??= new ResourceGraph(snapshot);
          byRef = undefined;
          return graph;
        },
        observedAt: cellTimes(snapshot),
        get cells() { return cells ??= new Map(snapshot.cells.map((cell) => [cell.id, cell])); },
        get labels() {
          return labels ??= snapshot.nodes.map((node) => [node.label.toLowerCase(), node] as const)
            .sort(([a, x], [b, y]) => compareText(a, b) || compareText(x.ref, y.ref));
        },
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
  readonly event: Exclude<ResourceEventKind, "recorded" | "seen_again">;
}

function changesOf(base: Snapshot, drift: Drift): { readonly nodes: ReadonlyMap<Ref, Change>; readonly edges: ReadonlyMap<string, EdgeChange>; observedAt(ref: Ref): string | undefined; proofOf(ref: Ref): Omit<Proof, "observedAt"> } {
  const nodes = new Map<Ref, Change>();
  for (const node of [...drift.unverified, ...drift.changed]) nodes.set(node.ref, { node, event: "changed" });
  for (const [event, items] of [["added", drift.added], ["discovered", drift.discovered], ["removed", drift.removed], ["lost", drift.unknown]] as const) {
    for (const node of items) nodes.set(node.ref, { node, event });
  }
  const times = cellTimes(base);
  const old = new Map(base.nodes.map((node) => [node.ref, node]));
  const cells = new Map(base.cells.map((cell) => [cell.id, cell]));
  return { nodes, edges: new Map(drift.edges.map((edge) => [edgeKey(edge), edge])), observedAt: (ref) => times.get(old.get(ref)?.cell ?? "") ?? (old.has(ref) ? base.createdAt : undefined),
    proofOf: (ref) => {
      const { cell, account, identity } = old.get(ref) as ResourceNode;
      return { cell, account, derived: identity === "derived", filter: cells.get(cell)?.filter, parent: cells.get(cell)?.parent ?? null };
    },
  };
}

const valuesOf = (node: ResourceNode): ReadonlyMap<string, AttrValue> => new Map([["label", node.label], ...Object.entries(node.attrs)]);

/**
 * What a reading adds to the last known values. A blank in a field that was not read keeps the older value, so that a
 * change is reported once, against the value before it, and a way back is a change too.
 */
function news(node: ResourceNode, memory: Pick<PendingNode, "known" | "blind">, unread: (ref: Ref, field: string) => boolean): Pick<PendingNode, "known" | "blind"> & { readonly fields: NodeChange["fields"]; readonly partly: boolean } {
  const now = valuesOf(node);
  const [known, blind] = [new Map(memory.known), new Set(memory.blind)];
  const fields: NodeChange["fields"][number][] = [];
  let partly = false;
  for (const name of [...new Set([...known.keys(), ...now.keys()])].sort(compareText)) {
    const [before, after] = [known.get(name) ?? null, now.get(name) ?? null];
    if (isBlank(after) && unread(node.ref, name)) {
      if (isBlank(before)) blind.add(name);
      else partly = true;
      continue;
    }
    if (!(isBlank(before) && blind.delete(name)) && canonicalJson(before) !== canonicalJson(after)) fields.push({ field: name, before, after });
    known.set(name, after);
  }
  return { known, blind, fields, partly };
}

function hold(holders: Map<Ref, Ref[]>, part: Ref, holder: Ref): void {
  if (holders.get(part)?.includes(holder) !== true) push(holders, part, holder);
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
