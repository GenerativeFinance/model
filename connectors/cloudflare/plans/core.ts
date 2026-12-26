// Shared primitives: refusals, canonical JSON, digests, closed shapes and redaction. No I/O.
import { createHash } from "node:crypto";

export type Json = null | boolean | number | string | readonly Json[] | { readonly [key: string]: Json };
export type JsonObject = { readonly [key: string]: Json };

/** A stable lower-case code and a detail that never repeats an input value. */
export class Refusal extends Error {
  readonly code: string;
  readonly detail: string;
  constructor(code: string, detail: string) {
    super(`${code}: ${detail}`);
    this.code = code;
    this.detail = detail;
  }
}

export function byCodePoint(a: string, b: string): number {
  const left = Array.from(a);
  const right = Array.from(b);
  for (let i = 0; i < Math.min(left.length, right.length); i++) {
    const gap = (left[i]!.codePointAt(0) ?? 0) - (right[i]!.codePointAt(0) ?? 0);
    if (gap !== 0) return gap;
  }
  return left.length - right.length;
}

/** The bytes GeFi's `canonical` produces for the same value. Only integers, because the two languages print fractions differently. */
export function canonical(value: unknown, depth = 0): string {
  if (depth > 40) throw new Refusal("invalid", "nested too deeply");
  if (value === null || typeof value === "boolean" || typeof value === "string") return JSON.stringify(value);
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value) || Object.is(value, -0)) throw new Refusal("invalid", "only safe integers have one spelling");
    return String(value);
  }
  if (Array.isArray(value)) return `[${value.map((item) => canonical(item, depth + 1)).join(",")}]`;
  if (typeof value === "object" && [Object.prototype, null].includes(Object.getPrototypeOf(value))) {
    const entries = Object.entries(value).sort(([a], [b]) => byCodePoint(a, b));
    return `{${entries.map(([key, item]) => `${JSON.stringify(key)}:${canonical(item, depth + 1)}`).join(",")}}`;
  }
  throw new Refusal("invalid", "not a JSON value");
}

export function sha256(data: string | Uint8Array): string {
  return createHash("sha256").update(data).digest("hex");
}

export function digest(value: unknown): string {
  return sha256(canonical(value));
}

export function same(a: unknown, b: unknown): boolean {
  return canonical(a) === canonical(b);
}

/** A deep, frozen copy, so nobody can change a value after its digest was taken. */
export function sealed<T>(value: T): T {
  const copy = JSON.parse(canonical(value)) as T;
  const freeze = (item: unknown): void => {
    if (item !== null && typeof item === "object") {
      Object.values(item).forEach(freeze);
      Object.freeze(item);
    }
  };
  freeze(copy);
  return copy;
}

// Closed shapes. A check names the path of a problem, never the value.

export type Check = (value: unknown, path: string) => void;

const wrong = (path: string, why: string): Refusal => new Refusal("invalid", `${path} ${why}`);

export const text = (pattern: RegExp, max = 255): Check => (value, path) => {
  if (typeof value !== "string" || value.length > max || !pattern.test(value)) throw wrong(path, "has the wrong form");
};
export const integer = (min: number, max: number): Check => (value, path) => {
  if (!Number.isSafeInteger(value) || (value as number) < min || (value as number) > max) throw wrong(path, `is not an integer from ${min} to ${max}`);
};
export const bool: Check = (value, path) => {
  if (typeof value !== "boolean") throw wrong(path, "is not true or false");
};
export const literal = (...allowed: readonly Json[]): Check => (value, path) => {
  if (!allowed.includes(value as Json)) throw wrong(path, "is not one of the allowed values");
};
export const orNull = (check: Check): Check => (value, path) => {
  if (value !== null) check(value, path);
};
export const list = (check: Check, max: number, min = 0): Check => (value, path) => {
  if (!Array.isArray(value) || value.length > max || value.length < min) throw wrong(path, `is not a list of ${min} to ${max}`);
  value.forEach((item, index) => check(item, `${path}[${index}]`));
};
export const closed = (fields: Readonly<Record<string, Check>>): Check => (value, path) => {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw wrong(path, "is not an object");
  const unknown = Object.keys(value).filter((key) => !Object.hasOwn(fields, key));
  if (unknown.length > 0) throw wrong(path, `has ${unknown.length} unknown field(s)`);
  for (const [key, check] of Object.entries(fields)) {
    if (!Object.hasOwn(value, key)) throw wrong(`${path}.${key}`, "is missing");
    check((value as Record<string, unknown>)[key], `${path}.${key}`);
  }
};

/** Sessions B and C write `ref_` and 40 hex digits. The rehearsals use readable names such as `ref-a`. */
export const REF = /^ref[-_][a-z0-9][a-z0-9-]{0,62}$/;
export const ALIAS = /^[a-z0-9][a-z0-9-]{0,62}$/;
export const NAME = /^[a-z0-9][a-z0-9_-]{0,62}$/;
export const DIGEST = /^[0-9a-f]{64}$/;
export const TIME = /^20\d\d-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d:[0-5]\dZ$/;
export const ref = text(REF);
export const alias = text(ALIAS);
export const name = text(NAME);
export const sha = text(DIGEST);
export const time: Check = (value, path) => {
  text(TIME)(value, path);
  if (new Date(value as string).toISOString().slice(0, 10) !== (value as string).slice(0, 10)) throw wrong(path, "is not a real date");
};

export function later(at: string, seconds: number): string {
  return new Date(Date.parse(at) + seconds * 1000).toISOString().replace(".000Z", "Z");
}

// Secrets

const CREDENTIAL = [
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/,
  /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/,
  /\b(?:ghp|gho|ghs|ghu|github_pat|sk|rk|xox[abps]|cfut|cfat|cfk)[_-][A-Za-z0-9_-]{16,}/,
  /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\./,
  /\bbearer\s+[A-Za-z0-9._~+/-]{12,}/i,
  /:\/\/[^/\s:@]+:[^/\s@]+@/,
];
export const SECRET_NAME = /secret|token|passw|api_?key|private_?key|credential|connection_?string/i;

/** Known credential forms, and any 40-character mix of cases and digits, which is what an older Cloudflare token looks like. */
export function looksSecret(value: string): boolean {
  if (CREDENTIAL.some((pattern) => pattern.test(value))) return true;
  return (value.match(/[A-Za-z0-9_-]{40,}/g) ?? []).some((run) => /[a-z]/.test(run) && /[A-Z]/.test(run) && /\d/.test(run));
}

export function refuseSecrets(value: unknown, path = "input"): void {
  if (typeof value === "string" && looksSecret(value)) throw new Refusal("secret_in_input", `${path} looks like a credential`);
  if (Array.isArray(value)) value.forEach((item, index) => refuseSecrets(item, `${path}[${index}]`));
  else if (value !== null && typeof value === "object") {
    for (const [key, item] of Object.entries(value)) {
      if (looksSecret(key)) throw new Refusal("secret_in_input", `a field name in ${path} looks like a credential`);
      refuseSecrets(item, `${path}.${key}`);
    }
  }
}

const PRIVATE = /@|\b\d{1,3}(?:\.\d{1,3}){3}\b|(?:[0-9a-f]{0,4}:){3,}/i;
const HIDDEN_FIELDS = new Set(["content", "expression", "vaultRef"]);

export interface DiffLine {
  readonly path: string;
  readonly change: "added" | "removed" | "changed";
  readonly before: Json;
  readonly after: Json;
}

/** What differs between two states. Addresses, rule texts and anything that looks private are named, not shown. */
export function redactedDiff(before: Json, after: Json, path = ""): DiffLine[] {
  if (same(before, after)) return [];
  const isObject = (value: Json): value is JsonObject => value !== null && typeof value === "object" && !Array.isArray(value);
  if (isObject(before) && isObject(after)) {
    const keys = [...new Set([...Object.keys(before), ...Object.keys(after)])].sort(byCodePoint);
    return keys.flatMap((key) => {
      const at = path === "" ? key : `${path}.${key}`;
      if (!Object.hasOwn(before, key)) return [{ path: at, change: "added" as const, before: null, after: shown(after[key]!, key) }];
      if (!Object.hasOwn(after, key)) return [{ path: at, change: "removed" as const, before: shown(before[key]!, key), after: null }];
      return redactedDiff(before[key]!, after[key]!, at);
    });
  }
  const key = path.split(".").at(-1) ?? "";
  const change = before === null ? "added" : after === null ? "removed" : "changed";
  return [{ path: path === "" ? "(all)" : path, change, before: shown(before, key), after: shown(after, key) }];
}

function shown(value: Json, key: string): Json {
  if (value === null || typeof value === "boolean" || typeof value === "number") return value;
  if (typeof value === "string") return HIDDEN_FIELDS.has(key) || PRIVATE.test(value) || looksSecret(value) ? "[redacted]" : value;
  if (Array.isArray(value)) return value.map((item) => shown(item as Json, key));
  return Object.fromEntries(Object.entries(value).map(([inner, item]) => [inner, shown(item as Json, inner)]));
}
