/**
 * An archive of the audit chains that somebody else can check, without the ledger, this host or a secret.
 *
 * It is a folder: one file for each chain, the checkpoints, and a manifest that names every file with its digest. The
 * host signs the manifest. Each manifest names the one before it, so a row of archives is a chain as well. A reviewer
 * needs the host's public key and, to notice an archive that is missing at the end, the digest that was noted elsewhere.
 * `src/gefi_model/policy/archive.py` checks the same folder with code that shares nothing with this file.
 *
 * It holds names, references and digests, and no body, secret or provider text. It is private all the same: it shows
 * who did what in a project.
 */
import { closeSync, copyFileSync, existsSync, fsyncSync, lstatSync, mkdirSync, openSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { canonical, digest, type Json, sha256, strictParse } from "../policy/canonical.ts";
import type { Ledger } from "../policy/ledger.ts";
import { Denied } from "../policy/reasons.ts";
import { closed, DIGEST, int, list, nullable, type Of, oneOf, text } from "../policy/shape.ts";
import type { HostKeys, HostSigner, Statement } from "../policy/signer.ts";
import { type Checkpoint, readCheckpoints } from "./checkpoint.ts";
import type { StoredEvent } from "./journal.ts";
import { exportChain, verifyExport } from "./review.ts";

const COUNT = int(0, Number.MAX_SAFE_INTEGER);
const POINTS = "checkpoints.jsonl";
const FILE = closed({ name: text(/^(?:chain-[a-z_][a-z0-9-]{0,62}|checkpoints)\.jsonl$/), sha256: DIGEST, bytes: COUNT });
const ARCHIVE = closed({
  contract: oneOf("gefi.cloudflare.audit-archive.v1"), integration: oneOf("mock", "sandbox"), made_at: COUNT, epoch: COUNT,
  /** Digest of the manifest before this one. */
  previous: nullable(DIGEST),
  chains: list(closed({ chain: text(/^[a-z_][a-z0-9-]{0,62}$/), events: int(1, Number.MAX_SAFE_INTEGER), head: DIGEST }), 10_000, 1),
  checkpoints: closed({ count: COUNT, head: nullable(DIGEST) }),
  files: list(FILE, 10_001, 2),
}); // prettier-ignore
export type Archive = Of<typeof ARCHIVE>;
const fileOf = (chain: string): string => `chain-${chain}.jsonl`;

function sync(path: string): void {
  const file = openSync(path, "r");
  try {
    fsyncSync(file);
  } finally {
    closeSync(file);
  }
}

/** Writes the folder and returns the digest of its manifest. Note it elsewhere, and give it to the next archive. */
export function makeArchive(ledger: Ledger, points: { readonly path: string; readonly keys: HostKeys; readonly noted: string | null }, signer: HostSigner, folder: string, previous: string | null, integration: Archive["integration"], now: number): string {
  if (existsSync(folder)) throw new Denied("restore_target_exists");
  const partial = join(dirname(folder), `.${basename(folder)}.partial`);
  rmSync(partial, { recursive: true, force: true });
  mkdirSync(partial, { recursive: true, mode: 0o700 });
  try {
    // First the checkpoints and then the chains. A chain only grows, so it reaches at least as far as they say.
    if (existsSync(points.path)) copyFileSync(points.path, join(partial, POINTS));
    else writeFileSync(join(partial, POINTS), "");
    const signed = readCheckpoints(join(partial, POINTS), points.keys, points.noted);
    const chains = ledger.journal.chains().map((chain) => {
      const { lines, head } = exportChain(ledger.journal, chain);
      writeFileSync(join(partial, fileOf(chain)), lines, { flag: "wx", mode: 0o600 });
      return { chain, events: lines.split("\n").length - 1, head: head! };
    });
    const files = [...chains.map((c) => fileOf(c.chain)), POINTS].sort().map((name) => {
      const raw = readFileSync(join(partial, name));
      sync(join(partial, name));
      return { name, sha256: sha256(raw), bytes: raw.length };
    });
    const last = signed.at(-1);
    const manifest = ARCHIVE({ contract: "gefi.cloudflare.audit-archive.v1", integration, made_at: now, epoch: ledger.status().epoch, previous, chains, checkpoints: { count: signed.length, head: last ? digest(last) : null }, files });
    const statement = signer.sign(manifest as unknown as Json);
    writeFileSync(join(partial, "manifest.json"), canonical(statement), { flag: "wx", mode: 0o600, flush: true });
    const problems = checkArchive(partial, points.keys).problems;
    if (problems.length > 0) throw new Denied("integrity_failed"); // An archive that nobody can accept is not left behind.
    renameSync(partial, folder);
    sync(dirname(folder));
    return digest(manifest);
  } finally {
    rmSync(partial, { recursive: true, force: true });
  }
}

export interface Finding {
  /**
   * `manifest`: not signed, or not in its form. `file`: missing, additional or other bytes. `chain`: its events do not
   * follow from each other. `cut`: a checkpoint names a later event. `rewritten`: a checkpoint names another event.
   * `checkpoints`: not signed, or not whole.
   */
  readonly kind: "manifest" | "file" | "chain" | "cut" | "rewritten" | "checkpoints";
  readonly about: string;
}
export interface Checked {
  readonly digest: string | null;
  readonly archive: Archive | null;
  /** Events behind the last checkpoint. Only the manifest vouches for them. */
  readonly unsigned: number;
  readonly problems: readonly Finding[];
}

/** After a restore, checkpoints count only up to where the backup ended. */
function heads(points: readonly Checkpoint[]): Map<string, Map<number, string>> {
  const all = new Map<string, Map<number, string>>();
  for (const point of points) {
    const kept = point.restored && new Map(point.restored.heads.map((h) => [h.chain, h.seq]));
    if (kept) for (const [chain, known] of all) for (const seq of known.keys()) if (seq > (kept.get(chain) ?? 0)) known.delete(seq);
    for (const h of [...(point.restored?.heads ?? []), ...point.heads]) all.set(h.chain, (all.get(h.chain) ?? new Map<number, string>()).set(h.seq, h.digest));
  }
  return all;
}

/** Looks at a folder and names everything that is wrong with it. It never throws and never writes. */
export function checkArchive(folder: string, keys: HostKeys): Checked {
  const problems: Finding[] = [];
  const say = (kind: Finding["kind"], about: string): void => void problems.push({ kind, about });
  let archive: Archive;
  let present: string[];
  try {
    present = readdirSync(folder).sort();
    archive = ARCHIVE(keys.verify(strictParse(readFileSync(join(folder, "manifest.json")))));
  } catch {
    return { digest: null, archive: null, unsigned: 0, problems: [{ kind: "manifest", about: "manifest.json" }] };
  }
  const listed = archive.files.map((f) => f.name);
  if (canonical(listed) !== canonical([...archive.chains.map((c) => fileOf(c.chain)), POINTS].sort())) say("manifest", "files");
  for (const name of present) if (name !== "manifest.json" && !listed.includes(name)) say("file", name);
  const content = new Map<string, string>();
  for (const { name, sha256: wanted, bytes } of archive.files) {
    try {
      const path = join(folder, name);
      const raw = lstatSync(path).isFile() ? readFileSync(path) : null;
      if (raw?.length === bytes && sha256(raw) === wanted) content.set(name, raw.toString("utf8"));
      else say("file", name);
    } catch {
      say("file", name);
    }
  }
  let points: Checkpoint[] = [];
  try {
    if (content.has(POINTS)) points = readCheckpoints(join(folder, POINTS), keys, archive.checkpoints.head);
    if (content.has(POINTS) && points.length !== archive.checkpoints.count) say("checkpoints", POINTS);
  } catch {
    say("checkpoints", POINTS);
  }
  const signed = heads(points);
  let unsigned = 0;
  for (const { chain, events, head } of archive.chains) {
    const lines = content.get(fileOf(chain));
    if (lines === undefined) continue; // Named above.
    let read: StoredEvent[];
    try {
      read = verifyExport(lines, head);
      if (read.length !== events || read.some((e) => e.chain !== chain)) throw new Denied("integrity_failed");
    } catch {
      say("chain", chain);
      continue;
    }
    const known = signed.get(chain) ?? new Map<number, string>();
    const top = Math.max(0, ...known.keys());
    if (top > events) say("cut", chain);
    else if ([...known].some(([seq, wanted]) => digest(read[seq - 1]) !== wanted)) say("rewritten", chain);
    unsigned += Math.max(0, events - top);
  }
  for (const [chain, known] of signed) if (known.size > 0 && !archive.chains.some((c) => c.chain === chain)) say("cut", chain);
  return { digest: digest(archive), archive, unsigned, problems };
}

/**
 * A row of archives, oldest first. Each has to be sound, to name the one before it and to continue its chains, and
 * `noted` has to be the last. A restore breaks the continuation, and only a checkpoint that names the restore allows it.
 */
export function checkArchives(folders: readonly string[], keys: HostKeys, noted: string): readonly Finding[] {
  const problems: Finding[] = [];
  let before: { folder: string; checked: Checked } | null = null;
  for (const folder of folders) {
    const checked = checkArchive(folder, keys);
    problems.push(...checked.problems.map((p) => ({ ...p, about: `${basename(folder)}: ${p.about}` })));
    if (checked.archive && checked.problems.length === 0) {
      if (checked.archive.previous !== (before?.checked.digest ?? null)) problems.push({ kind: "manifest", about: `${basename(folder)}: previous` });
      for (const old of before?.checked.archive?.chains ?? []) {
        const mine = checked.archive.chains.find((c) => c.chain === old.chain);
        const at = mine && mine.events >= old.events ? verifyExport(readFileSync(join(folder, fileOf(old.chain)), "utf8"), mine.head)[old.events - 1] : undefined;
        if (at && digest(at) === old.head) continue;
        const points = readCheckpoints(join(folder, POINTS), keys, undefined).slice(before!.checked.archive!.checkpoints.count);
        if (!points.some((p) => p.restored !== null)) problems.push({ kind: at ? "rewritten" : "cut", about: `${basename(folder)}: ${old.chain}` });
      }
    }
    before = { folder, checked };
  }
  if (before?.checked.digest !== noted) problems.push({ kind: "manifest", about: "the last archive is not the one that was noted" });
  return problems;
}

/** The newest checkpoint as one signed line, to be kept by somebody else. Nothing in it is secret. */
export function exportHead(path: string, keys: HostKeys, noted: string | null): string {
  if (readCheckpoints(path, keys, noted).length === 0) throw new Denied("observation_missing");
  return readFileSync(path, "utf8").trimEnd().split("\n").at(-1)!;
}
/** Whether these checkpoints still continue a line that was handed out earlier. */
export function continues(line: string, path: string, keys: HostKeys): boolean {
  try {
    const point = keys.verify(strictParse(line) as unknown as Statement);
    readCheckpoints(path, keys, digest(point));
    return true;
  } catch {
    return false;
  }
}
