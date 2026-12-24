/**
 * Shared accounting of Cloudflare's published limits: 1,200 REST requests per 5 minutes and token, and 300 GraphQL
 * queries per 5 minutes. The provider's own `Ratelimit` headers and `Retry-After` take precedence when they are tighter.
 */
import type { Audience, Clock } from "../contracts/v1/ports.ts";

const WINDOW_MS = 5 * 60 * 1000;
export const PUBLISHED_LIMITS: Readonly<Record<Audience, number>> = { rest: 1200, graphql: 300, "r2-s3": 1200, wrangler: 1200 };

export interface RateHeaders {
  readonly remaining: number | null;
  readonly resetMs: number | null;
  readonly retryAfterMs: number | null;
}

/** `Ratelimit: "default";r=50;t=30`, `Ratelimit-Policy: "burst";q=100;w=60` and `Retry-After`. */
export function readRateHeaders(headers: Readonly<Record<string, string>>, nowMs: number): RateHeaders {
  const items = [...(headers["ratelimit"] ?? "").matchAll(/"[^"]{0,64}"\s*;\s*r=(\d{1,9})\s*;\s*t=(\d{1,9})/g)].map(
    ([, r, t]) => ({ remaining: Number(r), resetMs: Number(t) * 1000 }),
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
  if (/^\d{1,9}$/.test(text)) return Number(text) * 1000;
  const at = /^[A-Z][a-z]{2}, \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} GMT$/.test(text) ? Date.parse(text) : Number.NaN;
  return Number.isNaN(at) ? null : Math.max(0, at - nowMs);
}

interface Bucket {
  sent: number[];
  blockedUntil: number;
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
    if (!bucket) this.#buckets.set(key, (bucket = { sent: [], blockedUntil: 0 }));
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
    bucket.sent.push(now);
    return 0;
  }

  /** Learn from an answer. Only ever makes the limit tighter. */
  observe(credential: string, audience: Audience, status: number, rate: RateHeaders, clock: Clock): void {
    const bucket = this.#bucket(credential, audience);
    const wait = Math.max(
      status === 429 ? (rate.retryAfterMs ?? rate.resetMs ?? 0) : 0,
      rate.remaining === 0 ? (rate.resetMs ?? 0) : 0,
    );
    bucket.blockedUntil = Math.max(bucket.blockedUntil, clock.now() + wait);
  }
}
