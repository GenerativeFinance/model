import { createHash } from "node:crypto";

/** Failure codes of the connector envelope (issue 59). `reason` is a stable lower-case detail. */
export type Code =
  | "invalid" | "denied" | "unavailable" | "rate_limited" | "stale" | "conflict"
  | "partial" | "timeout" | "unknown_effect" | "internal";

export class SignalError extends Error {
  readonly code: Code;
  readonly reason: string;
  constructor(code: Code, reason: string) {
    super(`${code}: ${reason}`);
    this.name = "SignalError";
    this.code = code;
    this.reason = reason;
  }
}

export const MINUTE = 60_000;
export const HOUR = 60 * MINUTE;
export const DAY = 24 * HOUR;

/** UTC milliseconds, from inclusive to exclusive. */
export interface Window {
  readonly from: number;
  readonly to: number;
}

const INSTANT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,3})?Z$/;

/** Strict UTC. An impossible date such as 30 February is refused, not rolled over. */
export function instant(text: unknown): number {
  if (typeof text !== "string" || !INSTANT.test(text)) throw new SignalError("invalid", "timestamp_malformed");
  const at = Date.parse(text);
  if (!Number.isFinite(at) || new Date(at).toISOString().slice(0, 19) !== text.slice(0, 19)) {
    throw new SignalError("invalid", "timestamp_malformed");
  }
  return at;
}

export function stamp(at: number): string {
  return new Date(at).toISOString().replace(".000Z", "Z");
}

export function requireWindow(window: Window, longest = DAY): Window {
  const { from, to } = window;
  if (!Number.isSafeInteger(from) || !Number.isSafeInteger(to) || from >= to) throw new SignalError("invalid", "window_malformed");
  if (to - from > longest) throw new SignalError("invalid", "window_too_long");
  return window;
}

function canonical(value: unknown): string {
  if (value === null || typeof value === "boolean" || typeof value === "string") return JSON.stringify(value);
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new SignalError("invalid", "number_not_finite");
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (typeof value === "object" && value !== undefined) {
    const entries = Object.entries(value).filter(([, item]) => item !== undefined);
    entries.sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${entries.map(([key, item]) => `${JSON.stringify(key)}:${canonical(item)}`).join(",")}}`;
  }
  throw new SignalError("invalid", "value_not_json");
}

/** SHA-256 of canonical JSON: sorted keys, no spaces. */
export function digest(value: unknown): string {
  return createHash("sha256").update(canonical(value)).digest("hex");
}

export type Json = Readonly<Record<string, unknown>>;

export function record(value: unknown, reason = "not_an_object"): Json {
  if (typeof value !== "object" || value === null || Array.isArray(value)) throw new SignalError("invalid", reason);
  return value as Json;
}

/** An object with exactly these keys. An unknown key is refused, never ignored. */
export function closed(value: unknown, required: readonly string[], optional: readonly string[] = []): Json {
  const found = record(value);
  for (const key of required) if (!Object.hasOwn(found, key)) throw new SignalError("invalid", "field_missing");
  for (const key of Object.keys(found)) {
    if (!required.includes(key) && !optional.includes(key)) throw new SignalError("invalid", "field_unknown");
  }
  return found;
}

export const LABEL = /^[a-z][a-z0-9_-]{0,63}$/;

export function label(value: unknown): string {
  if (typeof value !== "string" || !LABEL.test(value)) throw new SignalError("invalid", "label_malformed");
  return value;
}

export function count(value: unknown): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) throw new SignalError("invalid", "count_malformed");
  return value;
}

export function byText(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

export function must<T>(value: T | undefined | null, reason: string): T {
  if (value === undefined || value === null) throw new SignalError("internal", reason);
  return value;
}
