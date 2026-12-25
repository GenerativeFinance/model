/**
 * Canonical JSON and digests, byte-compatible with `gefi_model.canonical`.
 *
 * UTF-8, keys sorted by code point, no spaces, integers only. Fractions travel as decimal strings.
 */
import { createHash } from "node:crypto";

export type Json = null | boolean | number | string | readonly Json[] | { readonly [key: string]: Json };

const MAX_DEPTH = 64;

export class NotCanonical extends Error {
  override readonly name = "NotCanonical";
}

/** Compare by code point. The default JavaScript order is by UTF-16 unit, which differs above U+FFFF. */
export function byCodePoint(a: string, b: string): number {
  const length = Math.min(a.length, b.length);
  for (let i = 0; i < length; i += 1) {
    const x = a.charCodeAt(i);
    const y = b.charCodeAt(i);
    if (x === y) continue;
    const surrogateX = x >= 0xd800 && x <= 0xdfff;
    const surrogateY = y >= 0xd800 && y <= 0xdfff;
    return surrogateX === surrogateY ? x - y : surrogateX ? 1 : -1;
  }
  return a.length - b.length;
}

function write(value: unknown, depth: number): string {
  if (depth > MAX_DEPTH) throw new NotCanonical("nested too deeply");
  if (value === null || typeof value === "boolean") return String(value);
  if (typeof value === "string") {
    if (!value.isWellFormed()) throw new NotCanonical("string is not valid Unicode");
    // Python writes U+007F and U+2028 as they are, and so does JSON.stringify.
    return JSON.stringify(value);
  }
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value) || Object.is(value, -0)) throw new NotCanonical("only safe integers are allowed");
    return String(value);
  }
  if (Array.isArray(value)) return `[${value.map((item) => write(item, depth + 1)).join(",")}]`;
  if (typeof value === "object") {
    const prototype: unknown = Object.getPrototypeOf(value);
    // A Date or Map has no enumerable content, so different values would get the same digest.
    if (prototype !== Object.prototype && prototype !== null) throw new NotCanonical("not a plain object");
    const record = value as Record<string, unknown>;
    const keys = Object.keys(record).filter((key) => record[key] !== undefined).sort(byCodePoint);
    return `{${keys.map((key) => `${write(key, depth + 1)}:${write(record[key], depth + 1)}`).join(",")}}`;
  }
  throw new NotCanonical(`unsupported type ${typeof value}`);
}

export const canonical = (value: unknown): string => write(value, 0);
export const sha256 = (data: string | Uint8Array): string => createHash("sha256").update(data).digest("hex");
export const digest = (value: unknown): string => sha256(canonical(value));

/**
 * Copy untrusted input into plain data. Getters are never run, and class instances, symbols and `__proto__` are
 * refused, so that what was validated is what is used.
 */
export function plainCopy(value: unknown, depth = 0): Json {
  if (depth > 32) throw new NotCanonical("nested too deeply");
  if (value === null || typeof value === "string" || typeof value === "boolean") return value;
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new NotCanonical("number is not finite");
    return value;
  }
  if (typeof value !== "object") throw new NotCanonical(`unsupported type ${typeof value}`);
  const isArray = Array.isArray(value);
  const prototype: unknown = Object.getPrototypeOf(value);
  if (isArray ? prototype !== Array.prototype : prototype !== Object.prototype && prototype !== null) {
    throw new NotCanonical("not a plain object");
  }
  const read = (key: string | symbol): Json => {
    const property = Object.getOwnPropertyDescriptor(value, key);
    if (typeof key === "symbol" || !property || !("value" in property)) throw new NotCanonical("not plain data");
    return plainCopy(property.value, depth + 1);
  };
  if (isArray) {
    const length = value.length;
    if (Reflect.ownKeys(value).length !== length + 1) throw new NotCanonical("not a plain list");
    return Array.from({ length }, (_, i) => read(String(i)));
  }
  const copy: Record<string, Json> = {};
  for (const key of Reflect.ownKeys(value)) {
    if (key === "__proto__") throw new NotCanonical("forbidden key");
    copy[String(key)] = read(key);
  }
  return copy;
}
