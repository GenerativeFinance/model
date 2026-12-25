// A provider that exists only in memory. It keeps the documented limits of the real one and can lose or damage answers.
import { DatabaseSync } from "node:sqlite";
import { digest } from "../plans/core.ts";
import type { Json, JsonObject } from "../plans/core.ts";
import type { Observed, PlannedChange, Version } from "../plans/plan.ts";
import type { MigrationJournal } from "../changes/state/migrations.ts";
import { appliedNames } from "../changes/state/migrations.ts";
import { predict } from "../changes/state/resources.ts";
import type { Identity } from "./manifest.ts";
import { Rejected } from "./provider.ts";
import type { Command, Provider } from "./provider.ts";

/**
 * What goes wrong with the nth command. `lost_before`: it never arrived. `lost_after`: it worked, the answer did not come back.
 * `late`: like `lost_before`, but it arrives when `deliverLate` is called. `wrong_bytes`: other bytes were stored.
 */
export type Fault = "rejected" | "lost_before" | "lost_after" | "late" | "wrong_bytes";

export interface SeedVersion extends Version {
  readonly release: Identity;
}
export interface Seed {
  readonly resources: readonly Observed[];
  readonly versions: Readonly<Record<string, readonly SeedVersion[]>>;
  readonly journals: Readonly<Record<string, MigrationJournal>>;
  /** SQL that puts synthetic rows into a database, so that a migration can fail on data. */
  readonly rows?: Readonly<Record<string, string>>;
}

type Stored = Omit<SeedVersion, "release"> & { readonly release: Identity | null; readonly intent: string | null };

export class SimulatedCloud implements Provider {
  readonly simulated = true as const;
  readonly #resources = new Map<string, Observed>();
  readonly #versions = new Map<string, Stored[]>();
  readonly #databases = new Map<string, DatabaseSync>();
  readonly #journals: Seed["journals"];
  readonly #ours = new Set<string>();
  readonly #late: Command[] = [];
  readonly faults = new Map<number, Fault>();
  /** Effects per intent. More than one is a duplicate write. */
  readonly effects = new Map<string, number>();
  readonly unhealthy = new Map<string, unknown>();
  commands = 0;
  reads = 0;
  readsFail = false;
  /** Runs right after the nth command, to change the world behind the engine's back. */
  readonly after = new Map<number, () => void>();
  release: Identity | null = null;

  constructor(seed: Seed) {
    this.#journals = seed.journals;
    for (const item of seed.resources) {
      this.#resources.set(item.ref, item);
      if (item.kind === "d1_database") this.#database(item.ref, appliedNames(item.state).length, seed.rows?.[item.ref]);
    }
    for (const [ref, list] of Object.entries(seed.versions)) this.#versions.set(ref, list.map((item) => ({ ...item, intent: null })));
  }

  #database(ref: string, applied: number, rows?: string): DatabaseSync {
    const database = new DatabaseSync(":memory:", { allowExtension: false });
    for (const file of this.#journals[ref]?.files.slice(0, applied) ?? []) database.exec(new TextDecoder().decode(file.bytes));
    if (rows !== undefined) database.exec(rows);
    this.#databases.set(ref, database);
    return database;
  }

  #read(): void {
    this.reads++;
    if (this.readsFail) throw new Error("no answer");
  }
  observe(ref: string): Observed | null {
    this.#read();
    return this.#resources.get(ref) ?? null;
  }
  named(kind: string, name: string): Observed | null {
    this.#read();
    const field = kind === "worker" ? "worker" : "name";
    return [...this.#resources.values()].find((item) => item.kind === kind && (item.state as JsonObject)[field] === name) ?? null;
  }
  versions(ref: string): readonly Version[] {
    this.#read();
    return (this.#versions.get(ref) ?? []).map(({ intent: _intent, release: _release, ...item }) => item);
  }
  uploaded(ref: string, intent: string): string | null {
    this.#read();
    return this.#versions.get(ref)?.find((item) => item.intent === intent)?.version ?? null;
  }
  madeByUs(ref: string): boolean {
    return this.#ours.has(ref);
  }
  health(ref: string, version: string): unknown {
    this.#read();
    if (this.unhealthy.has(version)) return this.unhealthy.get(version);
    if (this.unhealthy.has(ref)) return this.unhealthy.get(ref);
    const found = this.#versions.get(ref)?.find((item) => item.version === version);
    return found === undefined ? null : { ok: true, release: found.release };
  }

  /** Somebody else's change, made without this connector. */
  meddle(ref: string, change: Partial<Observed> | null): void {
    const seen = this.#resources.get(ref);
    if (change === null) this.#resources.delete(ref);
    else if (seen !== undefined) this.#resources.set(ref, { ...seen, revision: seen.revision + 1, ...change });
    else this.#resources.set(ref, change as Observed);
  }
  deliverLate(): void {
    for (const command of this.#late.splice(0)) this.#apply(command, false);
  }

  send(command: Command): { readonly version: string | null } {
    const number = ++this.commands;
    const fault = this.faults.get(number);
    try {
      if (fault === "rejected") throw new Rejected("refused");
      if (fault === "late") this.#late.push(command);
      if (fault === "late" || fault === "lost_before") throw new Error("no answer");
      const version = this.#apply(command, fault === "wrong_bytes");
      if (fault === "lost_after") throw new Error("no answer");
      return { version };
    } finally {
      this.after.get(number)?.();
    }
  }

  #apply(command: Command, damage: boolean): string | null {
    const version = this.#effect(command, damage);
    this.effects.set(command.intent, (this.effects.get(command.intent) ?? 0) + 1);
    return version;
  }

  #effect({ change, step, intent, version }: Command, damage: boolean): string | null {
    const seen = this.#resources.get(change.ref) ?? null;
    if (step.kind === "upload") return this.#upload(change, intent, damage);
    if (step.kind === "traffic" || step.kind === "rollback") {
      const wanted = step.kind === "rollback" ? (change.desired as { version: string }).version : version;
      const list = this.#versions.get(change.ref) ?? [];
      const at = list.findIndex((item) => item.version === wanted);
      const state = seen?.state as (JsonObject & { active: readonly { version: string; percent: number }[] }) | undefined;
      if (state === undefined || at === -1 || at >= 100) throw new Rejected("version not available");
      if (list[at]!.lifecycleDigest !== state["lifecycleDigest"]) throw new Rejected("durable object lifecycle");
      if (list[at]!.bindings.some((item) => item.type !== "durable_object" && this.named(item.type === "service" ? "worker" : item.type, item.target) === null)) throw new Rejected("binding");
      const share = step.kind === "rollback" ? 100 : step.percent;
      const other = state.active.find((item) => item.version !== wanted);
      if (share < 100 && other === undefined) throw new Rejected("no second version");
      this.#put(change, { ...state, active: share === 100 ? [{ version: wanted!, percent: 100 }] : [{ version: wanted!, percent: share }, { version: other!.version, percent: 100 - share }] });
      return null;
    }
    if (change.action === "create") {
      if (seen !== null) throw new Rejected("exists");
      const name = (change.desired as JsonObject)["name"];
      if (change.kind !== "dns_record" && typeof name === "string" && this.named(change.kind, name) !== null) throw new Rejected("name in use");
      this.#create(change);
      return null;
    }
    if (seen === null) throw new Rejected("missing");
    if (change.action === "retire") {
      if (seen.dependents.length > 0) throw new Rejected("in use");
      this.#resources.delete(change.ref);
      this.#databases.delete(change.ref);
      return null;
    }
    if (change.action === "migrate") return this.#migrate(change, seen);
    this.#put(change, damage ? { ...(seen.state as JsonObject), damaged: true } : this.#merge(change, seen));
    if (change.kind === "worker_secret") this.#newVersion(String((change.desired as JsonObject)["worker"]), intent, true);
    if (change.kind === "worker" && change.action === "configure") this.#newVersion(change.ref, intent, false);
    return null;
  }

  #merge(change: PlannedChange, seen: Observed): Json {
    return predict(change, seen.state).state;
  }

  #put(change: PlannedChange, state: Json): void {
    const seen = this.#resources.get(change.ref)!;
    this.#resources.set(change.ref, { ...seen, revision: seen.revision + 1, state });
  }

  #create(change: PlannedChange): void {
    const first = [...this.#resources.values()][0]!;
    const { state } = predict(change, null);
    this.#resources.set(change.ref, {
      ref: change.ref, kind: change.kind, project: first.project, environment: first.environment, manager: first.manager,
      region: change.region, identity: digest(["simulated", change.ref]), revision: 1, state, dependents: [],
    });
    this.#ours.add(change.ref);
    if (change.kind === "d1_database") this.#database(change.ref, 0);
    if (change.kind === "queue_consumer") {
      const { queue, worker } = change.desired as { queue: string; worker: string };
      for (const target of [queue, worker]) {
        const seen = this.#resources.get(target);
        if (seen === undefined) throw new Rejected("missing");
        this.#resources.set(target, { ...seen, dependents: [...seen.dependents, change.ref] });
      }
    }
  }

  #upload(change: PlannedChange, intent: string, damage: boolean): string {
    const desired = change.desired as unknown as Version;
    const list = this.#versions.get(change.ref);
    const state = this.#resources.get(change.ref)?.state as JsonObject | undefined;
    if (list === undefined || state === undefined) throw new Rejected("first upload needs a deploy");
    if (desired.lifecycleDigest !== state["lifecycleDigest"]) throw new Rejected("durable object lifecycle");
    const version = `ref-version-${digest(intent).slice(0, 12)}`;
    list.unshift({
      version, intent, bundleDigest: damage ? digest("other bytes") : desired.bundleDigest, configDigest: desired.configDigest,
      lifecycleDigest: desired.lifecycleDigest, bindings: desired.bindings, databases: desired.databases,
      secretRevision: list[0]?.secretRevision ?? 1, release: this.release,
    });
    return version;
  }

  /** A settings or secret change makes a new version with the same code and activates it. */
  #newVersion(ref: string, intent: string, secret: boolean): void {
    const list = this.#versions.get(ref);
    const seen = this.#resources.get(ref);
    const current = list?.[0];
    if (list === undefined || seen === undefined || current === undefined) throw new Rejected("missing");
    const version = `ref-version-${digest(intent).slice(0, 12)}`;
    list.unshift({ ...current, version, intent, secretRevision: current.secretRevision + (secret ? 1 : 0) });
    this.#resources.set(ref, { ...seen, revision: seen.revision + 1, state: { ...(seen.state as JsonObject), active: [{ version, percent: 100 }] } });
  }

  /** Runs the files on a real SQLite in memory. A file that fails is undone as a whole, and the files before it stay. */
  #migrate(change: PlannedChange, seen: Observed): null {
    const database = this.#databases.get(change.ref)!;
    const { from, to } = change.desired as { from: number; to: number };
    const applied = [...appliedNames(seen.state)];
    if (applied.length !== from) throw new Rejected("history");
    for (const file of this.#journals[change.ref]!.files.slice(from, to)) {
      database.exec("BEGIN");
      try {
        database.exec(new TextDecoder().decode(file.bytes));
        database.exec("COMMIT");
      } catch {
        if (database.isTransaction) database.exec("ROLLBACK");
        throw new Rejected("migration failed");
      }
      applied.push(file.path);
      this.#put(change, { ...(seen.state as JsonObject), applied });
    }
    return null;
  }

  tables(ref: string): readonly string[] {
    return (this.#databases.get(ref)?.prepare("SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name").all() ?? []).map((row) => String(row["name"]));
  }
}
