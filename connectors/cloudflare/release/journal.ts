// Durable receipts. Each one is a file that is written once, names the one before it, and is on disk before anything is sent.
import { closeSync, fsyncSync, linkSync, mkdirSync, openSync, readdirSync, readFileSync, rmSync, writeSync } from "node:fs";
import { join } from "node:path";
import { canonical, digest, DIGEST, Refusal, sealed, sha256 } from "../plans/core.ts";
import type { JsonObject } from "../plans/core.ts";

export type State =
  | "planned" | "validated" | "awaiting_approval" | "authorized" | "dispatched" | "verifying"
  | "verified" | "failed" | "unknown_effect" | "recovering" | "halted";

/** Every allowed step. `verified` is final. `failed` and `halted` lead only to a recovery that has its own approval. */
export const TRANSITIONS: Readonly<Record<State, readonly State[]>> = {
  planned: ["validated", "failed", "halted"],
  validated: ["awaiting_approval", "halted"],
  awaiting_approval: ["awaiting_approval", "authorized", "failed", "halted"], // The step to itself records a refused approval.
  authorized: ["dispatched", "failed", "halted"],
  dispatched: ["verifying", "unknown_effect", "failed"],
  verifying: ["verifying", "dispatched", "verified", "failed", "halted"], // To itself: read back or confirmed, and waiting for the next call.
  unknown_effect: ["verifying", "failed", "recovering"],
  verified: [],
  failed: ["recovering"],
  halted: ["recovering"],
  recovering: ["failed"], // A recovered job stays failed. Only its reason says that it was recovered.
};

export interface Entry {
  readonly at: string;
  readonly from: State | null;
  readonly to: State;
  readonly reason: string;
  readonly step: number | null;
  readonly change: string | null;
  readonly facts: JsonObject;
}
export interface Receipt extends Entry {
  readonly contract: "gefi.cloudflare.receipt.d1";
  readonly integration: "simulated";
  readonly job: string;
  readonly seq: number;
  readonly previous: string | null;
  readonly digest: string;
}

/** `putOnce` returns false when the key already has a value. It is the only way to write. */
export interface Store {
  putOnce(key: string, value: string): boolean;
  get(key: string): string | null;
  list(folder: string): readonly string[];
}

export class MemoryStore implements Store {
  readonly #values = new Map<string, string>();
  putOnce(key: string, value: string): boolean {
    if (this.#values.has(key)) return false;
    this.#values.set(key, value);
    return true;
  }
  get(key: string): string | null {
    return this.#values.get(key) ?? null;
  }
  list(folder: string): readonly string[] {
    return [...this.#values.keys()].filter((key) => key.startsWith(`${folder}/`)).map((key) => key.slice(folder.length + 1)).sort();
  }
}

/** A linked file appears whole or not at all, and a second writer of the same name loses. */
export class FileStore implements Store {
  readonly #root: string;
  #count = 0;
  constructor(root: string) {
    this.#root = root;
  }
  #path(key: string): string {
    if (!/^[a-z]+\/[0-9a-z]+(?:\/[0-9a-z]+)?$/.test(key)) throw new Refusal("journal_key_invalid", "not a journal key");
    return join(this.#root, key);
  }
  putOnce(key: string, value: string): boolean {
    const path = this.#path(key);
    const folder = join(path, "..");
    mkdirSync(folder, { recursive: true, mode: 0o700 });
    const draft = join(this.#root, `draft-${process.pid}-${this.#count++}`);
    const file = openSync(draft, "wx", 0o600);
    try {
      writeSync(file, value);
      fsyncSync(file);
    } finally {
      closeSync(file);
    }
    try {
      linkSync(draft, path);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "EEXIST") return false;
      throw error;
    } finally {
      rmSync(draft);
    }
    // The name must survive a power loss too, and so must a new folder that holds it.
    for (const each of [folder, join(folder, ".."), this.#root]) {
      const handle = openSync(each, "r");
      fsyncSync(handle);
      closeSync(handle);
    }
    return true;
  }
  get(key: string): string | null {
    try {
      return readFileSync(this.#path(key), "utf8");
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
      throw error;
    }
  }
  list(folder: string): readonly string[] {
    try {
      return readdirSync(join(this.#root, folder)).sort();
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return [];
      throw error;
    }
  }
}

/** Which owner line was the newest one. `seq` is 0 when there was none. */
export interface NamedLine {
  readonly scope: string;
  readonly seq: number;
  readonly digest: string | null;
}
interface OwnerLine {
  /** Null when the environment was given back. */
  readonly job: string | null;
  readonly previous: string | null;
  readonly digest: string;
}

export class Journal {
  readonly #store: Store;
  constructor(store: Store) {
    this.#store = store;
  }

  /** All receipts of a job, after the chain, the order and every transition were checked again. */
  read(job: string): readonly Receipt[] {
    if (!DIGEST.test(job)) throw new Refusal("journal_key_invalid", "a job is named by its plan digest");
    const receipts: Receipt[] = [];
    for (const [index, name] of this.#store.list(`jobs/${job}`).entries()) {
      const damaged = new Refusal("journal_damaged", `receipt ${index + 1} is not what was written`);
      let receipt: Receipt;
      try {
        receipt = JSON.parse(this.#store.get(`jobs/${job}/${name}`) ?? "") as Receipt;
      } catch {
        throw damaged;
      }
      const { digest: own, ...body } = receipt;
      const last = receipts.at(-1) ?? null;
      const allowed = last === null ? receipt.from === null && receipt.to === "planned" : receipt.from === last.to && TRANSITIONS[last.to].includes(receipt.to);
      if (name !== key(index + 1) || receipt.seq !== index + 1 || receipt.job !== job || receipt.previous !== (last?.digest ?? null) || digest(body) !== own || !allowed) throw damaged;
      receipts.push(sealed(receipt));
    }
    return receipts;
  }

  /** Every job in the store, by name. */
  jobs(): readonly string[] {
    return [...new Set(this.#store.list("jobs").map((name) => name.split("/")[0]!))].sort();
  }

  append(job: string, entry: Entry): Receipt {
    const past = this.read(job);
    const last = past.at(-1) ?? null;
    if ((last?.to ?? null) !== entry.from) throw new Refusal("journal_conflict", "the job moved on in the meantime");
    if (last !== null && !TRANSITIONS[last.to].includes(entry.to)) throw new Refusal("transition_refused", `${last.to} does not lead to ${entry.to}`);
    const body = { contract: "gefi.cloudflare.receipt.d1", integration: "simulated", job, seq: past.length + 1, previous: last?.digest ?? null, ...entry } as const;
    const receipt = sealed({ ...body, digest: digest(body) });
    if (!this.#store.putOnce(`jobs/${job}/${key(receipt.seq)}`, canonical(receipt))) throw new Refusal("journal_conflict", "another process wrote this receipt first");
    return receipt;
  }

  /**
   * One job at a time per environment. Owners are numbered lines, so a hand-over is a single write that one job wins, and
   * the environment is never free in between. The holder stays the holder after a crash; nobody can wait it out.
   */
  holder(scope: string): string | null {
    return this.#owners(scope).at(-1)?.job ?? null;
  }
  /** Who held the environment directly before the present holder. Null when it was free. */
  previous(scope: string): string | null {
    return this.#owners(scope).at(-2)?.job ?? null;
  }
  /** `from` is the holder that the caller saw. Null means that the environment was free. */
  claim(scope: string, job: string, from: string | null): boolean {
    const lines = this.#ownersWhole(scope);
    const now = lines.at(-1)?.job ?? null;
    if (now === job) return true;
    return now === from && this.#own(scope, lines, job);
  }
  release(scope: string, job: string): void {
    const lines = this.#owners(scope);
    if (lines.at(-1)?.job === job) this.#own(scope, lines, null);
  }
  /** The newest owner line. A job that begins puts it into its receipt, so that a lost line is missed later. */
  ownerLine(scope: string): NamedLine {
    const lines = this.#owners(scope);
    return { scope: sha256(scope), seq: lines.length, digest: lines.at(-1)?.digest ?? null };
  }
  /** Whether a line that was noted earlier is still there. */
  hasOwnerLine(scope: string, { seq, digest: own }: NamedLine): boolean {
    return seq === 0 || this.#owners(scope)[seq - 1]?.digest === own;
  }
  /** Refuses when a receipt names an owner line that is not there. Nobody may take an environment on the word of such a store. */
  checkOwners(scope: string): void {
    this.#ownersWhole(scope);
  }
  #ownersWhole(scope: string): readonly OwnerLine[] {
    // The receipts come first. A line is older than its receipt, so another process at work here is never taken for a loss.
    const named = this.jobs().map((job) => this.read(job).find((item) => item.to === "authorized")?.facts["owner"] as unknown as NamedLine | undefined);
    const lines = this.#owners(scope);
    if (named.some((line) => line?.scope === sha256(scope) && lines[line.seq - 1]?.digest !== line.digest)) throw new Refusal("journal_damaged", "an owner line is missing");
    return lines;
  }
  #own(scope: string, lines: readonly OwnerLine[], job: string | null): boolean {
    const body = { job, previous: lines.at(-1)?.digest ?? null };
    return this.#store.putOnce(`claims/${sha256(scope)}/${key(lines.length + 1)}`, canonical({ ...body, digest: digest(body) }));
  }
  #owners(scope: string): readonly OwnerLine[] {
    const folder = `claims/${sha256(scope)}`;
    let previous: string | null = null;
    return this.#store.list(folder).map((name, index) => {
      const line = JSON.parse(this.#store.get(`${folder}/${name}`) ?? "null") as OwnerLine | null;
      if (name !== key(index + 1) || line === null || !(line.job === null || DIGEST.test(line.job)) || line.previous !== previous || line.digest !== digest({ job: line.job, previous: line.previous })) {
        throw new Refusal("journal_damaged", "an owner line is not what was written");
      }
      previous = line.digest;
      return line;
    });
  }

  /**
   * The right to work on a job for a limited time, as numbered lines. Two calls never work on one job at the same time,
   * and a call that died does not block the job for longer than its lease.
   */
  lease(job: string, now: string, until: string): (() => void) | null {
    const folder = `leases/${job}`;
    const names = this.#store.list(folder);
    const last = names.length === 0 ? null : (JSON.parse(this.#store.get(`${folder}/${names.at(-1)!}`) ?? "null") as { until: string } | null);
    if (names.length > 0 && typeof last?.until !== "string") throw new Refusal("journal_damaged", "a lease line is not what was written");
    if (last !== null && now < last.until) return null;
    if (!this.#store.putOnce(`${folder}/${key(names.length + 1)}`, canonical({ until }))) return null;
    // Given back early. Losing this write only means that the next call waits for the end of the lease.
    return () => void this.#store.putOnce(`${folder}/${key(names.length + 2)}`, canonical({ until: now }));
  }

  /** Sets an amount aside for a job, once per job and day, as a numbered line. Two writers cannot take the same line. */
  reserve(day: string, job: string, microusd: number, cap: number): boolean {
    const folder = `spend/${day}`;
    for (;;) {
      const names = this.#store.list(folder);
      const lines = names.map((name, index) => {
        const line = JSON.parse(this.#store.get(`${folder}/${name}`) ?? "null") as { job: string; microusd: number } | null;
        if (name !== key(index + 1) || line === null || !Number.isSafeInteger(line.microusd) || line.microusd < 0) throw new Refusal("journal_damaged", "a spending line is not what was written");
        return line;
      });
      if (lines.some((line) => line.job === job)) return true;
      if (lines.reduce((sum, line) => sum + line.microusd, 0) + microusd > cap) return false;
      if (this.#store.putOnce(`${folder}/${key(names.length + 1)}`, canonical({ job, microusd }))) return true;
    }
  }

  /** An approval works for one job. The same job may ask again after a crash. */
  spend(nonce: string, job: string): boolean {
    const name = `nonces/${sha256(nonce)}`;
    return this.#store.putOnce(name, job) || this.#store.get(name) === job;
  }
}

const key = (seq: number): string => String(seq).padStart(6, "0");
