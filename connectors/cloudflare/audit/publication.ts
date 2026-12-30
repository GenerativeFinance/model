import { existsSync, linkSync, mkdirSync, mkdtempSync, renameSync, rmSync, unlinkSync } from "node:fs";
import { dirname, join } from "node:path";
import { Denied } from "../policy/reasons.ts";

/** Each writer owns its staging directory. A retry or competing writer never removes an earlier writer's files. */
export function staged<T>(target: string, work: (directory: string) => T): T {
  if (existsSync(target)) throw new Denied("restore_target_exists");
  const parent = dirname(target);
  mkdirSync(parent, { recursive: true, mode: 0o700 });
  const staging = mkdtempSync(join(parent, ".gefi-audit-"));
  try {
    return work(staging);
  } finally {
    rmSync(staging, { recursive: true, force: true });
  }
}

/** A published archive or backup is nonempty. A directory rename cannot replace one on the same filesystem. */
export function publishFolder(staging: string, target: string): void {
  if (existsSync(target)) throw new Denied("restore_target_exists");
  try {
    renameSync(staging, target);
  } catch (error) {
    if (existsSync(target)) throw new Denied("restore_target_exists");
    throw error;
  }
}

/** Publish a closed SQLite file without replacing an existing target, even under competing restores. */
export function publishLedger(staging: string, target: string): void {
  try {
    linkSync(staging, target);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "EEXIST") throw new Denied("restore_target_exists");
    throw error;
  }
  unlinkSync(staging);
}
