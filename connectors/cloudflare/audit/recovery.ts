/**
 * Backup and restore of the authority ledger, with the rules of PR 90: a backup is named by its manifest digest,
 * which is noted elsewhere. A restore needs a place that does not exist yet. It ends halted, with every withdrawal
 * applied again and with an epoch that makes every older approval, profile activation and cursor useless.
 *
 * What a restore cannot bring back is what happened after the backup. Used approvals are covered by the epoch, and
 * changed resources by the state check of each plan. Budgets and open attempts of that time are lost, so look at the
 * provider's own audit log before the halt is released.
 */
import { chmodSync, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { canonical, digest, sha256, strictParse } from "../policy/canonical.ts";
import type { Keyring } from "../policy/keyring.ts";
import { Ledger } from "../policy/ledger.ts";
import { codeOf, Denied } from "../policy/reasons.ts";
import { closed, DIGEST, int, list, nullable, type Of, oneOf, text } from "../policy/shape.ts";
import { type Entry, highestEpoch, withdrawalsIn } from "./register.ts";
import { disagreements } from "./review.ts";

const FILE = "authority.sqlite";
const COUNT = int(0, Number.MAX_SAFE_INTEGER);
const MANIFEST = closed({
  contract: oneOf("gefi.cloudflare.backup.v1"),
  created_at: COUNT,
  sha256: DIGEST,
  bytes: COUNT,
  epoch: COUNT,
  register_entries: COUNT,
  register_head: nullable(DIGEST),
  chains: list(closed({ chain: text(/^[a-z_][a-z0-9-]{0,62}$/), head: DIGEST }), 10_000),
});
export type Manifest = Of<typeof MANIFEST>;

const headOf = (entries: readonly Entry[]): string | null => (entries.length ? digest(entries.at(-1)) : null);

/** Returns the manifest digest. Keep it outside the backup. The copy holds no credential, but it is private. */
export function backUp(ledger: Ledger, folder: string, register: readonly Entry[], now: number): string {
  if (existsSync(folder)) throw new Denied("restore_target_exists");
  const partial = join(dirname(folder), `.${basename(folder)}.partial`);
  rmSync(partial, { recursive: true, force: true });
  mkdirSync(partial, { recursive: true, mode: 0o700 });
  try {
    const file = join(partial, FILE);
    ledger.copyTo(file);
    chmodSync(file, 0o600);
    const raw = readFileSync(file);
    const copy = new Ledger(file, ledger.keyring, () => now); // Opening it checks its schema and every chain.
    let manifest: Manifest;
    try {
      // A backup of an edited ledger would give the edit a digest that somebody notes. A withdrawal that is in the
      // register and not yet in the ledger is no edit: it is written there first, and a restore applies it.
      if (disagreements(copy).length > 0) throw new Denied("integrity_failed");
      const chains = copy.journal.chains().map((chain) => ({ chain, head: copy.journal.verify(chain)! }));
      manifest = MANIFEST({ contract: "gefi.cloudflare.backup.v1", created_at: now, sha256: sha256(raw), bytes: raw.length, epoch: copy.status().epoch, register_entries: register.length, register_head: headOf(register), chains });
    } finally {
      copy.close();
    }
    writeFileSync(join(partial, "manifest.json"), canonical(manifest), { flag: "wx", mode: 0o600 });
    renameSync(partial, folder);
    return digest(manifest);
  } finally {
    rmSync(partial, { recursive: true, force: true });
  }
}

/** The manifest, only if it is the one that was noted. */
export function readManifest(folder: string, notedDigest: string): Manifest {
  let manifest: Manifest;
  try {
    if (readdirSync(folder).sort().join() !== `${FILE},manifest.json`) throw new Denied("backup_invalid");
    manifest = MANIFEST(strictParse(readFileSync(join(folder, "manifest.json"))));
  } catch {
    throw new Denied("backup_invalid");
  }
  if (digest(manifest) !== notedDigest) throw new Denied("backup_invalid");
  return manifest;
}

export interface Restored {
  readonly manifest_digest: string;
  readonly backup_age_seconds: number;
  readonly minimum_epoch: number;
  readonly withdrawals_replayed: number;
  readonly register_entries_after_backup: number;
  readonly interrupted: { cancelled: number; unknown: number; failed: number };
  readonly integration: "mock" | "sandbox";
}

/** `register` comes from `readRegister` with the head that was noted elsewhere. */
export function restore(folder: string, notedDigest: string, target: string, register: readonly Entry[], keyring: Keyring, clock: () => number): Restored {
  if (existsSync(target)) throw new Denied("restore_target_exists");
  const manifest = readManifest(folder, notedDigest);
  let raw: Buffer;
  try {
    raw = readFileSync(join(folder, FILE));
  } catch {
    throw new Denied("backup_invalid");
  }
  if (sha256(raw) !== manifest.sha256) throw new Denied("backup_invalid");
  const heads = new Set<string | null>([null, ...register.map((e) => digest(e))]);
  if (register.length < manifest.register_entries || !heads.has(manifest.register_head)) throw new Denied("register_required");
  const staging = `${target}.restoring`;
  rmSync(staging, { force: true });
  writeFileSync(staging, raw, { flag: "wx", mode: 0o600 });
  try {
    const epoch = Math.max(manifest.epoch, highestEpoch(register));
    const ledger = new Ledger(staging, keyring, clock);
    let replayed: number;
    let interrupted: Restored["interrupted"];
    try {
      ledger.engageHalt(epoch);
      replayed = ledger.block(withdrawalsIn(register));
      interrupted = ledger.recover(true);
      const status = ledger.status();
      const missing = withdrawalsIn(register).some((w) => !ledger.withdrawn(w.node, w.identity));
      if (!status.halted || status.epoch < epoch || missing) throw new Denied("backup_invalid");
      for (const { chain, head } of manifest.chains) ledger.journal.verify(chain, head);
    } finally {
      ledger.close();
    }
    renameSync(staging, target);
    return {
      manifest_digest: notedDigest, backup_age_seconds: Math.max(0, clock() - manifest.created_at), minimum_epoch: epoch, withdrawals_replayed: replayed,
      register_entries_after_backup: register.length - manifest.register_entries, interrupted, integration: "mock",
    }; // prettier-ignore
  } catch (error) {
    throw new Denied(codeOf(error) === "internal" ? "backup_invalid" : codeOf(error));
  } finally {
    rmSync(staging, { force: true });
  }
}
