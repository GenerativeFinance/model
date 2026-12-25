import type { Clock } from "../contracts/v1/ports.ts";
import { ConnectorError } from "../contracts/v1/errors.ts";

export const systemClock: Clock = {
  now: () => Date.now(),
  after: (ms, callback) => {
    const timer = setTimeout(callback, ms);
    return () => clearTimeout(timer);
  },
  random: () => Math.random(),
};

export const timestamp = (ms: number): string => new Date(Math.floor(ms / 1000) * 1000).toISOString().replace(".000Z", "Z");

/** One time limit for everything a call does. It aborts `signal` when it passes or when the caller cancels. */
export class Deadline {
  readonly #controller = new AbortController();
  readonly #cancelTimer: () => void;
  readonly #clock: Clock;
  readonly #endsAt: number;
  readonly #outer: AbortSignal | undefined;
  readonly #onOuterAbort = () => this.#controller.abort(new ConnectorError("cancelled"));

  constructor(clock: Clock, ms: number, outer?: AbortSignal) {
    this.#clock = clock;
    this.#endsAt = clock.now() + ms;
    this.#outer = outer;
    this.#cancelTimer = clock.after(ms, () => this.#controller.abort(new ConnectorError("deadline_exceeded")));
    if (outer?.aborted) this.#onOuterAbort();
    else outer?.addEventListener("abort", this.#onOuterAbort, { once: true });
  }

  get signal(): AbortSignal {
    return this.#controller.signal;
  }
  get remainingMs(): number {
    return Math.max(0, this.#endsAt - this.#clock.now());
  }

  /** Settle with `work`, or reject as soon as the limit passes. `work` keeps running but nobody waits for it. */
  race<T>(work: Promise<T>): Promise<T> {
    const { signal } = this;
    return new Promise<T>((resolve, reject) => {
      const stop = () => reject(signal.reason as Error);
      if (signal.aborted) {
        work.catch(() => undefined);
        return stop();
      }
      signal.addEventListener("abort", stop, { once: true });
      work.then(resolve, reject).finally(() => signal.removeEventListener("abort", stop));
    });
  }

  sleep(ms: number): Promise<void> {
    let cancel = () => {};
    const wait = new Promise<void>((resolve) => {
      cancel = this.#clock.after(ms, resolve);
    });
    return this.race(wait).finally(() => cancel());
  }

  /** Release the timer. Call it once the work is over. */
  end(): void {
    this.#cancelTimer();
    this.#outer?.removeEventListener("abort", this.#onOuterAbort);
  }
}
