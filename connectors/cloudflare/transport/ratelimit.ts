/**
 * Local defaults per credential and audience: 1,200 REST requests and a conservative 300 GraphQL requests per five
 * minutes. Cloudflare's GraphQL limit also depends on query cost. Provider headers may impose tighter limits.
 */
import type { Audience, Clock } from "../contracts/v1/ports.ts";

const WINDOW_MS = 5 * 60 * 1000;
/** The published limits reset within minutes. A longer wait is a mistake, and it would lock the credential for good. */
export const MAX_WAIT_MS = 60 * 60 * 1000;
/**
 * For refusals that name no time. The first one can concern a single operation, and its call waits by itself before it tries
 * again. From the second in a row all calls wait: half a second, then twice as long each time.
 */
const STRIKE_MS = 500;
const MAX_STRIKE_MS = 60_000;
const MAX_TRACKED_WINDOWS = 32;
export const PUBLISHED_LIMITS: Readonly<Record<Audience, number>> = { rest: 1200, graphql: 300, "r2-s3": 1200, wrangler: 1200 };

interface RateWindow { readonly name: string; readonly remaining: number; readonly resetMs: number }

export interface RateHeaders {
  readonly remaining: number | null;
  readonly resetMs: number | null;
  readonly retryAfterMs: number | null;
  readonly windows?: readonly RateWindow[];
}

/** `Ratelimit: "default";r=50;t=30`, `Ratelimit-Policy: "burst";q=100;w=60` and `Retry-After`. */
export function readRateHeaders(headers: Readonly<Record<string, string>>, nowMs: number): RateHeaders {
  const items = [...(headers["ratelimit"] ?? "").matchAll(/"([^"]{0,64})"\s*;\s*r=(\d{1,9})\s*;\s*t=(\d{1,9})/g)].map(
    ([, name, r, t]) => ({ name: name!, remaining: Number(r), resetMs: Math.min(MAX_WAIT_MS, Number(t) * 1000) }),
  );
  // Several limits can apply. The one with the least left decides, and among equals the one that resets last.
  const tightest = items.sort((a, b) => a.remaining - b.remaining || b.resetMs - a.resetMs)[0];
  return {
    remaining: tightest?.remaining ?? null,
    resetMs: tightest?.resetMs ?? null,
    retryAfterMs: readRetryAfter(headers["retry-after"], nowMs),
    windows: items,
  };
}

export function readRetryAfter(value: string | undefined, nowMs: number): number | null {
  if (value === undefined) return null;
  const text = value.trim();
  if (/^\d{1,9}$/.test(text)) return Math.min(MAX_WAIT_MS, Number(text) * 1000);
  const at = /^[A-Z][a-z]{2}, \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} GMT$/.test(text) ? Date.parse(text) : Number.NaN;
  return Number.isNaN(at) ? null : Math.min(MAX_WAIT_MS, Math.max(0, at - nowMs));
}

interface Bucket {
  sent: number[];
  blockedUntil: number;
  /** What the provider said is left under each named policy, less what was sent since. */
  left: Map<string, { count: number; until: number }> | null;
  /** Refusals in a row that named no time. */
  strikes: number;
}

/** One instance per process. Buckets are per credential, because the provider counts per user or token. */
export class RateAccountant {
  readonly #buckets = new Map<string, Bucket>();
  readonly #limits: Readonly<Record<Audience, number>>;

  constructor(limits: Partial<Record<Audience, number>> = {}) {
    this.#limits = { ...PUBLISHED_LIMITS, ...limits };
  }

  #bucket(credential: string, audience: Audience): Bucket {
    const key = `${audience}\n${credential}`;
    let bucket = this.#buckets.get(key);
    if (!bucket) this.#buckets.set(key, (bucket = { sent: [], blockedUntil: 0, left: null, strikes: 0 }));
    return bucket;
  }

  /** Inspect the wait before asking for credentials. The caller must still admit at the point of sending. */
  wait(credential: string, audience: Audience, clock: Clock): number {
    return this.#capacity(credential, audience, clock, false);
  }

  /** Count one request and return 0, or count nothing and return how long to wait. */
  admit(credential: string, audience: Audience, clock: Clock): number {
    return this.#capacity(credential, audience, clock, true);
  }

  #capacity(credential: string, audience: Audience, clock: Clock, reserve: boolean): number {
    const now = clock.now();
    const bucket = this.#bucket(credential, audience);
    if (bucket.blockedUntil > now) return bucket.blockedUntil - now;
    const cutoff = now - WINDOW_MS;
    if (bucket.sent.length && bucket.sent[0]! <= cutoff) {
      const firstLive = bucket.sent.findIndex((at) => at > cutoff);
      bucket.sent = firstLive < 0 ? [] : bucket.sent.slice(firstLive);
    }
    if (bucket.sent.length >= this.#limits[audience]) return (bucket.sent[0] ?? now) + WINDOW_MS - now;
    if (bucket.left) {
      let wait = 0;
      for (const [name, window] of bucket.left) {
        if (window.until <= now) bucket.left.delete(name);
        else if (window.count <= 0) wait = Math.max(wait, window.until - now);
      }
      if (wait) return wait;
      if (reserve) for (const window of bucket.left.values()) window.count -= 1;
      if (bucket.left.size === 0) bucket.left = null;
    }
    if (reserve) bucket.sent.push(now);
    return 0;
  }

  /**
   * Learn from an answer. Only ever makes the limit tighter. Requests that were already out when the provider first named
   * a number are not subtracted from it, so the first moments are not exact.
   */
  observe(credential: string, audience: Audience, status: number, rate: RateHeaders, clock: Clock): void {
    const bucket = this.#bucket(credential, audience);
    const now = clock.now();
    const hint = rate.retryAfterMs ?? rate.resetMs;
    if (status === 429 && hint === null) bucket.strikes += 1;
    else if (status < 400) bucket.strikes = 0;
    const windows = rate.windows ?? (rate.remaining !== null && rate.resetMs !== null
      ? [{ name: "", remaining: rate.remaining, resetMs: rate.resetMs }] : []);
    if (windows.length) {
      const left = bucket.left ??= new Map();
      for (const [name, window] of left) if (window.until <= now) left.delete(name);
      for (const { name, remaining, resetMs } of windows) {
        const until = now + resetMs;
        const live = left.get(name);
        // Answers arrive in any order. An overlapping observation does not give requests back.
        if (live) left.set(name, { count: Math.min(live.count, remaining), until: Math.max(live.until, until) });
        else if (left.size < MAX_TRACKED_WINDOWS) left.set(name, { count: remaining, until });
        else bucket.blockedUntil = Math.max(bucket.blockedUntil, until);
      }
    }
    const wait = Math.max(
      status === 429 ? (hint ?? (bucket.strikes < 2 ? 0 : Math.min(MAX_STRIKE_MS, STRIKE_MS * 2 ** Math.min(bucket.strikes - 2, 10)))) : 0,
      status === 503 ? rate.retryAfterMs ?? 0 : 0,
      rate.remaining === 0 ? (rate.resetMs ?? 0) : 0,
    );
    bucket.blockedUntil = Math.max(bucket.blockedUntil, now + wait);
  }
}
