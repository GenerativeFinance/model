/**
 * Shared accounting of Cloudflare's published limits: 1,200 REST requests per 5 minutes and token, and 300 GraphQL
 * queries per 5 minutes. The provider's own `Ratelimit` headers and `Retry-After` take precedence when they are tighter.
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
export const PUBLISHED_LIMITS: Readonly<Record<Audience, number>> = { rest: 1200, graphql: 300, "r2-s3": 1200, wrangler: 1200 };

export interface RateHeaders {
  readonly remaining: number | null;
  readonly resetMs: number | null;
  readonly retryAfterMs: number | null;
}

/** `Ratelimit: "default";r=50;t=30`, `Ratelimit-Policy: "burst";q=100;w=60` and `Retry-After`. */
export function readRateHeaders(headers: Readonly<Record<string, string>>, nowMs: number): RateHeaders {
  const items = [...(headers["ratelimit"] ?? "").matchAll(/"[^"]{0,64}"\s*;\s*r=(\d{1,9})\s*;\s*t=(\d{1,9})/g)].map(
    ([, r, t]) => ({ remaining: Number(r), resetMs: Math.min(MAX_WAIT_MS, Number(t) * 1000) }),
  );
  // Several limits can apply. The one with the least left decides, and among equals the one that resets last.
  const tightest = items.sort((a, b) => a.remaining - b.remaining || b.resetMs - a.resetMs)[0];
  return {
    remaining: tightest?.remaining ?? null,
    resetMs: tightest?.resetMs ?? null,
    retryAfterMs: readRetryAfter(headers["retry-after"], nowMs),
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
  /** What the provider said is left until a time, less what was sent since. */
  left: { count: number; until: number } | null;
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

  /** Count one request and return 0, or count nothing and return how long to wait. */
  admit(credential: string, audience: Audience, clock: Clock): number {
    const now = clock.now();
    const bucket = this.#bucket(credential, audience);
    if (bucket.blockedUntil > now) return bucket.blockedUntil - now;
    const firstLive = bucket.sent.findIndex((at) => at > now - WINDOW_MS);
    bucket.sent = firstLive < 0 ? [] : bucket.sent.slice(firstLive);
    if (bucket.sent.length >= this.#limits[audience]) return (bucket.sent[0] ?? now) + WINDOW_MS - now;
    if (bucket.left && bucket.left.until <= now) bucket.left = null;
    if (bucket.left && bucket.left.count <= 0) return bucket.left.until - now;
    if (bucket.left) bucket.left.count -= 1;
    bucket.sent.push(now);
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
    if (rate.remaining !== null && rate.resetMs !== null) {
      const live = bucket.left && bucket.left.until > now ? bucket.left : null;
      // Answers arrive in any order, so inside one period the lowest number holds.
      bucket.left = live ? { ...live, count: Math.min(live.count, rate.remaining) } : { count: rate.remaining, until: now + rate.resetMs };
    }
    const wait = Math.max(
      status === 429 ? (hint ?? (bucket.strikes < 2 ? 0 : Math.min(MAX_STRIKE_MS, STRIKE_MS * 2 ** Math.min(bucket.strikes - 2, 10)))) : 0,
      rate.remaining === 0 ? (rate.resetMs ?? 0) : 0,
    );
    bucket.blockedUntil = Math.max(bucket.blockedUntil, now + wait);
  }
}
