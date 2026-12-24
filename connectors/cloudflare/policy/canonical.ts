/**
 * Canonical JSON and strict parsing. Byte-compatible with `gefi_model.canonical` in the model repository, so digests
 * and signatures can be compared across both: UTF-8, keys in code point order, no whitespace, integers only.
 */
import { createHash } from "node:crypto";
import { Denied, type Reason } from "./reasons.ts";

export type Json = null | boolean | number | string | readonly Json[] | { readonly [key: string]: Json };

const MAX_DEPTH = 64;
export const MAX_DOCUMENT_BYTES = 256 * 1024;

/** Code point order. The default order of JavaScript compares UTF-16 units and differs above U+FFFF. */
function byCodePoint(a: string, b: string): number {
  const x = Array.from(a, (c) => c.codePointAt(0)!);
  const y = Array.from(b, (c) => c.codePointAt(0)!);
  for (let i = 0; i < Math.min(x.length, y.length); i++) if (x[i] !== y[i]) return x[i]! - y[i]!;
  return x.length - y.length;
}

export function canonical(value: unknown, depth = 0): string {
  if (depth > MAX_DEPTH) throw new Denied("document_malformed");
  if (value === null || typeof value === "boolean") return String(value);
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value) || Object.is(value, -0)) throw new Denied("document_malformed");
    return String(value);
  }
  if (typeof value === "string") {
    if (!value.isWellFormed()) throw new Denied("document_malformed");
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) return `[${Array.from(value, (v) => canonical(v, depth + 1)).join(",")}]`;
  if (typeof value === "object") {
    const proto: unknown = Object.getPrototypeOf(value);
    if (proto !== Object.prototype && proto !== null) throw new Denied("document_malformed");
    const entries = Object.entries(value).sort(([a], [b]) => byCodePoint(a, b));
    return `{${entries.map(([k, v]) => `${canonical(k, depth + 1)}:${canonical(v, depth + 1)}`).join(",")}}`;
  }
  throw new Denied("document_malformed");
}

export const sha256 = (raw: string | Uint8Array): string => createHash("sha256").update(raw).digest("hex");
export const digest = (value: unknown): string => sha256(canonical(value));

/** Parse JSON. Refuses duplicate keys, fractions, exponents, unsafe integers, `__proto__` and excess size or depth. */
export function strictParse(raw: string | Uint8Array, code: Reason = "document_malformed"): Json {
  if (raw.length > MAX_DOCUMENT_BYTES) throw new Denied(code);
  let text: string;
  try {
    text = typeof raw === "string" ? raw : new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(raw);
    JSON.parse(text); // The platform parser decides what is JSON. The walk below adds what it lets through.
  } catch {
    throw new Denied(code);
  }
  let at = 0;
  const fail = (): never => {
    throw new Denied(code);
  };
  const space = (): void => {
    while (at < text.length && " \t\r\n".includes(text[at]!)) at++;
  };
  const string = (): string => {
    const start = at++;
    while (text[at] !== '"') at += text[at] === "\\" ? 2 : 1;
    const value = JSON.parse(text.slice(start, ++at)) as string;
    return value.isWellFormed() ? value : fail();
  };
  const read = (depth: number): Json => {
    if (depth > MAX_DEPTH) fail();
    space();
    const first = text[at]!;
    if (first === '"') return string();
    if (first === "[") {
      const out: Json[] = [];
      at++;
      space();
      if (text[at] === "]") return at++, out;
      for (;;) {
        out.push(read(depth + 1));
        space();
        if (text[at++] === "]") return out;
      }
    }
    if (first === "{") {
      const out: { [key: string]: Json } = {};
      at++;
      space();
      if (text[at] === "}") return at++, out;
      for (;;) {
        space();
        const key = string();
        if (key === "__proto__" || Object.hasOwn(out, key)) fail();
        space();
        at++; // the colon
        out[key] = read(depth + 1);
        space();
        if (text[at++] === "}") return out;
      }
    }
    const token = /^(?:true|false|null|-?\d+(?![\d.eE]))/.exec(text.slice(at, at + 32))?.[0] ?? fail();
    at += token.length;
    const value = JSON.parse(token) as Json;
    return typeof value === "number" && (!Number.isSafeInteger(value) || Object.is(value, -0)) ? fail() : value;
  };
  return read(0);
}
