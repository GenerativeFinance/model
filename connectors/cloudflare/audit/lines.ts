/**
 * Appending to a file of chained lines when several processes hold it open.
 *
 * Each of them knows the file as it was when it read it. Without a lock two could add the same number, and a file with
 * one number twice is refused as a whole from then on. The lock is SQLite's own, so the system releases it after a crash.
 */
import { closeSync, fsyncSync, openSync, writeSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { Denied } from "../policy/reasons.ts";

/** Run `work` while no other process does so for this file. `work` has to read the file again. */
export function alone<T>(path: string, work: (append: (line: string) => void) => T, wait = 10_000): T {
  let lock: DatabaseSync;
  try {
    lock = new DatabaseSync(`${path}.lock`, { timeout: wait });
  } catch {
    throw new Denied("internal");
  }
  try {
    try {
      lock.exec("BEGIN EXCLUSIVE");
    } catch {
      throw new Denied("internal");
    }
    return work((line) => {
      const file = openSync(path, "a", 0o600);
      try {
        writeSync(file, `${line}\n`);
        fsyncSync(file);
      } finally {
        closeSync(file);
      }
    });
  } finally {
    lock.close();
  }
}
