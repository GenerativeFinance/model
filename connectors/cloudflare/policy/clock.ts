/**
 * The limits of the host's clock.
 *
 * Every end time in this package is compared with the wall clock, and whoever can set that clock could bring an approval
 * back to life or end one early. The ledger refuses a clock that is behind its last decision. It cannot see one that was
 * moved forward, or moved back by less than the time since that decision. This clock compares the wall clock with the
 * monotonic one, which nobody can set. When both do not agree about the time that has passed, it stops for good, and
 * only a person who starts the host again can go on.
 *
 * What it cannot see: a clock that was wrong before the process started, or that runs a little wrong all the time by less
 * than the tolerance. For that a host needs a time source of its own. None is connected here.
 */
import { Denied } from "./reasons.ts";

export interface Clocks {
  /** Seconds since 1970, which an administrator can set. */
  readonly wall: () => number;
  /** Seconds from any fixed point, which only move forward. */
  readonly monotonic: () => number;
  /** How far both may differ, in seconds. A slow correction by a time service stays below it. */
  readonly tolerance: number;
  /** The host was started not earlier than this, for example the time of the last checkpoint. */
  readonly notBefore?: number;
}
const system = { wall: () => Date.now() / 1000, monotonic: () => performance.now() / 1000 };

/** Whole seconds, or a refusal. Once it has refused, it refuses always. */
export function boundedClock({ wall, monotonic, tolerance, notBefore = 0 }: Clocks = { ...system, tolerance: 5 }): () => number {
  if (!(tolerance > 0)) throw new Denied("clock_moved_backwards");
  const start = { wall: wall(), monotonic: monotonic() };
  let trusted = Number.isFinite(start.wall) && Number.isFinite(start.monotonic) && start.wall >= notBefore;
  return () => {
    const [now, passed] = [wall(), monotonic() - start.monotonic];
    // Written so that a value that is no number is not trusted either.
    trusted &&= passed >= 0 && Math.abs(now - start.wall - passed) <= tolerance;
    if (!trusted) throw new Denied("clock_moved_backwards");
    return Math.floor(now);
  };
}
