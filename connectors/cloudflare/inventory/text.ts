/** Provider and repository text is data. It is bounded and stripped of controls before it enters the graph. */
const CONTROLS = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu;
export const MAX_TEXT = 256;
export const REDACTED = "[redacted]";

/** Shapes of common credentials. A last line of defence behind the closed attribute lists, not the main control. */
const CREDENTIAL = new RegExp(
  [
    "-----BEGIN [A-Z ]*PRIVATE KEY",
    "\\bBearer\\s+\\S{12,}",
    "\\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{8,}",
    "\\bsk-[A-Za-z0-9_-]{16,}",
    "\\bgh[pousr]_[A-Za-z0-9]{20,}",
    "\\bgithub_pat_[A-Za-z0-9_]{20,}",
    "\\bAKIA[0-9A-Z]{16}\\b",
    "\\bxox[abprs]-[A-Za-z0-9-]{10,}",
    "\\beyJ[A-Za-z0-9_-]{8,}\\.[A-Za-z0-9_-]{8,}\\.",
    "://[^/\\s:@]+:[^/\\s@]+@",
  ].join("|"),
  "u",
);

export function cleanText(value: string): string {
  const cleaned = value.replace(CONTROLS, "").trim();
  if (CREDENTIAL.test(cleaned)) return REDACTED;
  const points = [...cleaned];
  return points.length > MAX_TEXT ? `${points.slice(0, MAX_TEXT - 1).join("")}…` : cleaned;
}

export function looksLikeCredential(value: string): boolean {
  return CREDENTIAL.test(value);
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Field readers for untrusted JSON. A wrong type reads as absent and never coerces. */
export function str(source: Record<string, unknown>, field: string): string | null {
  const value = own(source, field);
  return typeof value === "string" && value !== "" ? value : null;
}

export function num(source: Record<string, unknown>, field: string): number | null {
  const value = own(source, field);
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function bool(source: Record<string, unknown>, field: string): boolean | null {
  const value = own(source, field);
  return typeof value === "boolean" ? value : null;
}

export function rec(source: Record<string, unknown>, field: string): Record<string, unknown> {
  const value = own(source, field);
  return isRecord(value) ? value : {};
}

export function list(source: Record<string, unknown>, field: string): readonly unknown[] {
  const value = own(source, field);
  return Array.isArray(value) ? value : [];
}

export function strings(source: Record<string, unknown>, field: string): readonly string[] {
  return list(source, field).filter((item): item is string => typeof item === "string");
}

/** Accept only a member of a closed set, so free text cannot travel through an enum field. */
export function oneOf<T extends string>(value: string | null, allowed: readonly T[]): T | "other" | null {
  if (value === null) return null;
  return (allowed as readonly string[]).includes(value) ? (value as T) : "other";
}

function own(source: Record<string, unknown>, field: string): unknown {
  return Object.hasOwn(source, field) ? source[field] : undefined;
}
