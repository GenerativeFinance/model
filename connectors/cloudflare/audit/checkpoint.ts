/**
 * Signed heads of every audit chain, in a file outside the ledger.
 *
 * A hash chain shows an edited or missing event in its middle. Whoever can write the ledger could still cut its end,
 * write a chain anew or put back an old copy. A checkpoint makes each of these visible: it says which head a chain had
 * at which number, and it is signed with a key that the ledger does not hold.
 *
 * Note the digest of the newest checkpoint somewhere else again, or the end of this file can be cut as well.
 */
import { existsSync, readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { canonical, digest, type Json, sha256, strictParse } from "../policy/canonical.ts";
import type { Ledger } from "../policy/ledger.ts";
import { Denied } from "../policy/reasons.ts";
import { alone } from "./lines.ts";
import type { Manifest } from "./recovery.ts";
import { closed, DIGEST, int, list, nullable, type Of, oneOf, text } from "../policy/shape.ts";
import type { HostKeys, HostSigner } from "../policy/signer.ts";

const COUNT = int(0, Number.MAX_SAFE_INTEGER);
const CHAIN = text(/^[a-z_][a-z0-9-]{0,62}$/);
const HEAD = closed({ chain: CHAIN, seq: int(1, Number.MAX_SAFE_INTEGER), digest: DIGEST });
const CHECKPOINT = closed({
  contract: oneOf("gefi.cloudflare.audit-checkpoint.v1"), seq: int(1, Number.MAX_SAFE_INTEGER), previous: nullable(DIGEST), at: COUNT, epoch: COUNT,
  heads: list(HEAD, 10_000), register_head: nullable(DIGEST),
  /** The backup that this ledger was restored from just before, and where its chains ended. What came after is lost. */
  restored: nullable(closed({ manifest_digest: DIGEST, heads: list(HEAD, 10_000) })),
}); // prettier-ignore
export type Checkpoint = Of<typeof CHECKPOINT>;

/** All checkpoints, only if each is signed, the chain is whole and it still holds the digest that was noted elsewhere. `undefined`: nothing is known yet. */
export function readCheckpoints(path: string, keys: HostKeys, noted: string | null | undefined): Checkpoint[] {
  const lines = existsSync(path) ? readFileSync(path, "utf8").split("\n") : [""];
  if (lines.pop() !== "") throw new Denied("integrity_failed");
  let previous: string | null = null;
  let seen = noted === undefined || (noted === null && lines.length === 0);
  const out = lines.map((line, i) => {
    const point = CHECKPOINT(keys.verify(strictParse(line, "integrity_failed")));
    if (point.seq !== i + 1 || point.previous !== previous) throw new Denied("integrity_failed");
    previous = digest(point);
    seen ||= previous === noted;
    return point;
  });
  if (!seen) throw new Denied("register_required");
  return out;
}

export class Checkpoints {
  readonly #path: string;
  readonly #keys: HostKeys;
  readonly #signer: HostSigner;
  readonly #clock: () => number;
  #all: Checkpoint[];
  constructor(path: string, signer: HostSigner, keys: HostKeys, noted: string | null, clock: () => number) {
    this.#path = path;
    this.#signer = signer;
    this.#keys = keys;
    this.#clock = clock;
    this.#all = readCheckpoints(path, keys, noted);
  }
  all(): readonly Checkpoint[] {
    return this.#all;
  }
  /**
   * Record the present heads and return the digest to note elsewhere. A ledger that contradicts an earlier checkpoint is
   * refused, so damage can never be signed as if it were the new truth. After a restore, give the manifest of the
   * backup. Then everything up to that backup still has to agree.
   */
  record(ledger: Ledger, registerHead: string | null, manifest: Manifest | null = null): string {
    return alone(this.#path, (append) => {
      // Another process may have recorded something since. Its checkpoints bind this ledger as well.
      const known = this.#all.at(-1);
      this.#all = readCheckpoints(this.#path, this.#keys, known && digest(known));
      return this.#record(append, ledger, registerHead, manifest);
    });
  }
  #record(append: (line: string) => void, ledger: Ledger, registerHead: string | null, manifest: Manifest | null): string {
    const { journal } = ledger;
    const heads = journal.chains().map((chain) => ({ chain, digest: journal.verify(chain)!, seq: journal.head(chain)!.seq }));
    const restored = manifest && {
      manifest_digest: digest(manifest),
      heads: manifest.chains.map(({ chain, head }) => {
        const at = journal.events(chain).find((e) => digest(e) === head);
        if (!at) throw new Denied("backup_invalid");
        return { chain, digest: head, seq: at.seq };
      }),
    };
    if (examine(ledger.path, this.#all, restored).problems.length > 0) throw new Denied("integrity_failed");
    const last = this.#all.at(-1);
    const point = CHECKPOINT({ contract: "gefi.cloudflare.audit-checkpoint.v1", seq: (last?.seq ?? 0) + 1, previous: last ? digest(last) : null, at: this.#clock(), epoch: ledger.status().epoch, heads, register_head: registerHead, restored });
    const signed = this.#signer.sign(point as unknown as Json);
    this.#keys.verify(signed); // A checkpoint that nobody can check later is worse than an error now.
    append(canonical(signed));
    this.#all.push(point);
    return digest(point);
  }
}

export interface Problem {
  readonly chain: string;
  /**
   * `damaged`: an event does not fit the one before it. `rewritten`: a whole chain, but not the one that was signed.
   * `cut`: the signed head is beyond the end. `missing`: no event at all. `unprotected`: the triggers that forbid
   * changes are gone. `unreadable`: this is no ledger.
   */
  readonly kind: "damaged" | "rewritten" | "cut" | "missing" | "unprotected" | "unreadable";
  /** The last event that can be trusted, and how many signed ones are lost or in doubt after it. */
  readonly good_to: number;
  readonly lost: number;
}
export interface Examination {
  readonly state: "intact" | "damaged";
  /** Events that no checkpoint covers yet. The chain protects their order, and nothing protects its end. */
  readonly unsigned: number;
  readonly problems: readonly Problem[];
}

/**
 * Look at a ledger file without opening it as one, so that a damaged file can still be examined. Nothing is changed.
 */
export function examine(file: string, checkpoints: readonly Checkpoint[], justRestored: Checkpoint["restored"] = null): Examination {
  const unreadable: Examination = { state: "damaged", unsigned: 0, problems: [{ chain: "_host", kind: "unreadable", good_to: 0, lost: 0 }] };
  if (!existsSync(file)) return unreadable;
  const db = new DatabaseSync(file, { readOnly: true, timeout: 10_000 });
  try {
    const problems: Problem[] = [];
    const triggers = db.prepare("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'audit'").all().map((r) => String(r.name));
    if (!triggers.includes("audit_no_update") || !triggers.includes("audit_no_delete")) problems.push({ chain: "_host", kind: "unprotected", good_to: 0, lost: 0 });

    // After a restore, the end of each chain was lost on purpose. Earlier heads count only up to there.
    const signed = new Map<string, Map<number, string>>();
    const apply = (restored: Checkpoint["restored"]): void => {
      if (!restored) return;
      const kept = new Map(restored.heads.map((h) => [h.chain, h.seq]));
      for (const [chain, heads] of signed) for (const seq of heads.keys()) if (seq > (kept.get(chain) ?? 0)) heads.delete(seq);
      add(restored.heads);
    };
    const add = (heads: Checkpoint["heads"]): void => heads.forEach((h) => signed.set(h.chain, (signed.get(h.chain) ?? new Map<number, string>()).set(h.seq, h.digest)));
    for (const p of checkpoints) {
      apply(p.restored);
      add(p.heads);
    }
    apply(justRestored);
    const present = db.prepare("SELECT DISTINCT chain FROM audit").all().map((r) => String(r.chain));
    let unsigned = 0;
    for (const chain of [...new Set([...present, ...signed.keys()])].sort()) {
      const heads = signed.get(chain) ?? new Map<number, string>();
      const top = Math.max(0, ...heads.keys());
      let [seq, good, previous]: [number, number, string | null] = [0, 0, null];
      let kind: Problem["kind"] | null = null;
      for (const row of db.prepare("SELECT seq, digest, body FROM audit WHERE chain = ? ORDER BY seq").iterate(chain)) {
        seq++;
        const body = safe(String(row.body));
        const fits = sha256(String(row.body)) === row.digest && Number(row.seq) === seq && body?.seq === seq && body.previous === previous && body.chain === chain;
        if (!fits) kind = "damaged";
        else if (heads.has(seq) && heads.get(seq) !== row.digest) kind = "rewritten";
        if (kind) break;
        previous = String(row.digest);
        // A head that was signed vouches for all before it. Without one, only the chain itself speaks for an event.
        if (heads.has(seq) || heads.size === 0) good = seq;
      }
      if (!kind && seq < top) kind = seq === 0 ? "missing" : "cut";
      if (!kind) unsigned += seq - top;
      // Behind the last good head, a chain that was written anew looks like a whole one. So only that head counts.
      else problems.push({ chain, kind, good_to: good, lost: Math.max(0, top - good) });
    }
    return { state: problems.length > 0 ? "damaged" : "intact", unsigned, problems };
  } catch {
    return unreadable;
  } finally {
    db.close();
  }
}
const safe = (body: string): { seq?: unknown; previous?: unknown; chain?: unknown } | null => {
  try {
    return JSON.parse(body) as { seq?: unknown };
  } catch {
    return null;
  }
};
