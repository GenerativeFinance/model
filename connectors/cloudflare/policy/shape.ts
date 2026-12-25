/** Closed document schemas. No coercion, no defaults, no unknown fields, and no input text in an error. */
import { Denied, type Reason } from "./reasons.ts";

export type Shape<T> = (value: unknown) => T;
export type Of<S> = S extends Shape<infer T> ? T : never;

const bad = (code: Reason = "document_malformed"): never => {
  throw new Denied(code);
};

export const text =
  (pattern: RegExp, code: Reason = "identifier_malformed"): Shape<string> =>
  (v) =>
    typeof v === "string" && v.length <= 512 && pattern.test(v) ? v : bad(typeof v === "string" ? code : undefined);

export const int =
  (min: number, max: number): Shape<number> =>
  (v) =>
    typeof v === "number" && Number.isSafeInteger(v) && v >= min && v <= max ? v : bad();

export const bool: Shape<boolean> = (v) => (typeof v === "boolean" ? v : bad());

export const oneOf =
  <const T extends readonly string[]>(...allowed: T): Shape<T[number]> =>
  (v) =>
    typeof v === "string" && allowed.includes(v) ? (v as T[number]) : bad();

export const nullable =
  <T>(shape: Shape<T>): Shape<T | null> =>
  (v) =>
    v === null ? null : shape(v);

export const list =
  <T>(shape: Shape<T>, max: number, min = 0): Shape<readonly T[]> =>
  (v) =>
    Array.isArray(v) && v.length >= min && v.length <= max ? Object.freeze(Array.from(v, shape)) : bad();

/** A list of names without repeats. */
export const names =
  <T extends string>(shape: Shape<T>, max: number, min = 0): Shape<readonly T[]> =>
  (v) => {
    const out = list(shape, max, min)(v);
    return new Set(out.map((n) => n.toLowerCase())).size === out.length ? out : bad();
  };

export const closed =
  <F extends Record<string, Shape<unknown>>>(fields: F): Shape<{ readonly [K in keyof F]: Of<F[K]> }> =>
  (v) => {
    if (typeof v !== "object" || v === null || Array.isArray(v)) return bad();
    const keys = Reflect.ownKeys(v);
    if (keys.length !== Object.keys(fields).length || !keys.every((k) => typeof k === "string" && Object.hasOwn(fields, k)))
      return bad();
    const out: Record<string, unknown> = {};
    for (const [key, shape] of Object.entries(fields)) out[key] = shape((v as Record<string, unknown>)[key]);
    return Object.freeze(out) as { readonly [K in keyof F]: Of<F[K]> };
  };

export const DIGEST = text(/^[0-9a-f]{64}$/);
/** Lower case only, so two names never differ by case alone, and no `%`, `/`, `.` or other encoding. */
export const NAME = text(/^[a-z][a-z0-9-]{0,62}$/);
export const NONCE = text(/^[0-9a-f]{32}$/);
export const ENV = oneOf("dev", "staging", "prod");
export type Env = Of<typeof ENV>;

const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;
export const time: Shape<string> = (v) => {
  if (typeof v !== "string" || !TIME.test(v)) return bad();
  const ms = Date.parse(v);
  return Number.isFinite(ms) && new Date(ms).toISOString() === v.replace("Z", ".000Z") ? v : bad();
};
export const seconds = (stamp: string): number => Date.parse(stamp) / 1000;
export const stamp = (at: number): string => new Date(at * 1000).toISOString().replace(".000Z", "Z");
