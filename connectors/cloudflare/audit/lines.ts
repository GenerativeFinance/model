/**
 * Files of chained lines: the register of withdrawals and the checkpoints.
 *
 * Several processes may hold one open. Each knows the file as it was when it read it. Without a lock two could add the
 * same number, and a file with one number twice is refused as a whole from then on. The lock is SQLite's own, so the
 * system releases it after a crash.
 *
 * A line counts once its line break is on the disk, and only then is its digest handed out to be noted elsewhere. So a
 * last line without a line break was never confirmed to anyone.
 */
import { closeSync, existsSync, fstatSync, fsyncSync, ftruncateSync, openSync, readFileSync, rmSync, writeFileSync, writeSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { sha256 } from "../policy/canonical.ts";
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
    return work((line) => append(path, line));
  } finally {
    lock.close();
  }
}

type Write = (file: number, bytes: Buffer) => number;
/** The whole line, or the file as it was. A full disk takes a part of a line without any error. */
export function append(path: string, line: string, write: Write = (file, bytes) => writeSync(file, bytes)): void {
  const file = openSync(path, "a", 0o600);
  try {
    const before = fstatSync(file).size;
    const bytes = Buffer.from(`${line}\n`);
    try {
      if (write(file, bytes) !== bytes.length) throw new Denied("internal");
      fsyncSync(file);
    } catch (error) {
      ftruncateSync(file, before);
      fsyncSync(file);
      throw error;
    }
  } finally {
    closeSync(file);
  }
}

/**
 * For an operator, after a crash in the middle of a write: put the unfinished last line aside, and nothing else. `read`
 * has to accept what is left, together with the head that was noted elsewhere. If it does not, the file has lost more
 * than an unfinished line, and it stays as it is.
 *
 * Returns the file that holds the unfinished line, or null when the last line was whole. An entry that was cut short was
 * never confirmed, so make it again. `OperatorActions.unregistered` names the withdrawals that the register lacks.
 */
export function dropUnfinished(path: string, read: (path: string) => unknown): string | null {
  return alone(path, () => {
    if (!existsSync(path)) throw new Denied("register_required");
    const raw = readFileSync(path);
    const end = raw.lastIndexOf(10) + 1;
    if (end === raw.length) return read(path), null;
    const [whole, rest] = [raw.subarray(0, end), raw.subarray(end)];
    const [trial, aside] = [`${path}.trial`, `${path}.unfinished-${sha256(rest).slice(0, 16)}`];
    writeFileSync(trial, whole, { mode: 0o600 });
    try {
      read(trial);
    } finally {
      rmSync(trial, { force: true });
    }
    writeFileSync(aside, rest, { mode: 0o600, flush: true });
    const file = openSync(path, "r+");
    try {
      ftruncateSync(file, end);
      fsyncSync(file);
    } finally {
      closeSync(file);
    }
    return aside;
  });
}
