/**
 * What may leave the provider boundary. Fields are allowed by name and type. Everything else is dropped and counted.
 * Kept text is data, never an instruction: it is shortened, stripped of control characters and screened for secrets.
 */
import { canonical, type Json } from "../policy/canonical.ts";
import type { Kind, Operation } from "../policy/operations.ts";
import type { Secret } from "../identity/vault.ts";

type Field =
  | "label" // short text
  | "text" // longer text
  | "int"
  | "bool"
  | "time"
  | "digest"
  | { readonly enum: readonly string[] }
  | { readonly list: Field; readonly max: number }
  | { readonly fields: Readonly<Record<string, Field>> }
  | { readonly link: Kind; readonly zoned?: boolean }; // a provider ID, replaced by the project's own reference

export type LinkOf = (kind: Kind, id: string, zoned: boolean) => string | null;
export interface Redaction {
  dropped: number;
  shortened: number;
  screened: number;
  unowned_links: number;
}
export interface Redacted {
  readonly data: Json;
  readonly redaction: Readonly<Redaction>;
}

const META = { revision: "label", state: "label", created_at: "time", modified_at: "time" } as const;
const BINDING: Field = {
  fields: { name: "label", type: { enum: ["d1", "r2", "kv", "queue", "service", "secret_text", "plain_text"] }, d1: { link: "d1" }, r2: { link: "r2" }, kv: { link: "kv" }, queue: { link: "queue" }, service: { link: "worker" } },
};
const CONFIG: Partial<Record<Kind, Readonly<Record<string, Field>>>> = {
  zone: { ...META, plan: "label" },
  worker: { ...META, compatibility_date: "label", bindings: { list: BINDING, max: 100 }, routes: { list: { link: "worker_route", zoned: true }, max: 100 } },
  worker_route: { ...META, worker: { link: "worker" } },
  pages_project: { ...META, production_branch: "label" },
  d1: { ...META, location: "label", jurisdiction: "label", size_bytes: "int", tables: "int" },
  r2: { ...META, location: "label", jurisdiction: "label", public_access: "bool" },
  kv: { ...META },
  queue: { ...META, consumers: "int" },
  dns_record: { ...META, type: { enum: ["A", "AAAA", "CNAME", "TXT", "MX", "NS", "SRV", "CAA"] }, proxied: "bool", ttl: "int" }, // never the value
  zone_setting: { ...META, value: "label" },
  ruleset: { ...META, phase: "label", rules: "int" },
  access_app: { ...META, type: "label", session_duration: "label" },
  access_policy: { ...META, decision: { enum: ["allow", "deny", "bypass", "non_identity"] }, precedence: "int" },
  api_shield: { ...META, operations: "int" },
};
const SENSITIVE: Partial<Record<Operation, Field>> = {
  inspect_schema: { fields: { tables: { list: { fields: { name: "label", columns: { list: "label", max: 200 } } }, max: 200 } } },
  inspect_keys: { fields: { count: "int", prefixes: { list: "label", max: 50 } } },
  read_source: { fields: { content_digest: "digest", size_bytes: "int" } }, // never the source
};

export function projectionFor(operation: Operation, kind: Kind): Field {
  return SENSITIVE[operation] ?? { fields: CONFIG[kind] ?? META };
}

// Formats of well-known credentials, and long random-looking words after a telling name.
const SECRETS = [
  /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*/g,
  /\bAKIA[0-9A-Z]{16}\b/g,
  /\bgh[pousr]_[A-Za-z0-9]{36,}/g,
  /\bgithub_pat_[A-Za-z0-9_]{22,}/g,
  /\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}/g,
  /\bxox[baprs]-[A-Za-z0-9-]{10,}/g,
  /\bAIza[0-9A-Za-z_-]{35}/g,
  /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*/g,
  /\b(?:bearer|basic)\s+[A-Za-z0-9+/_.=~-]{16,}/gi,
  /\b(?:api[_-]?key|auth(?:orization)?|password|passwd|secret|token|x-auth-key)\b["']?\s*[:=]\s*["']?[^\s"',;]{6,}/gi,
  /\bsynthetic-[0-9a-f]{16,}/g,
  /\b[A-Za-z0-9_-]{40,}\b(?<![0-9a-f]{64}|ref_[0-9a-f]{40})/g,
];
// Control characters, zero-width characters, direction marks and the invisible tag block.
const HIDDEN = /[\p{Cc}\p{Cf}\p{Co}\p{Cs}\u2028\u2029\u{e0000}-\u{e007f}]/gu;

export function cleanText(raw: string, max: number, count: Redaction): string {
  let out = raw.slice(0, 16_384).normalize("NFC").replace(HIDDEN, " ");
  for (const pattern of SECRETS)
    out = out.replace(pattern, () => {
      count.screened++;
      return "[screened]";
    });
  if (out.length > max || raw.length > 16_384) {
    count.shortened++;
    out = `${out.slice(0, max)}…`;
  }
  return out.toWellFormed();
}

function apply(field: Field, value: Json, link: LinkOf, count: Redaction, depth: number): Json | undefined {
  const drop = (): undefined => {
    count.dropped++;
    return undefined;
  };
  if (value === null) return null;
  if (depth > 8) return drop();
  if (field === "label" || field === "text")
    return typeof value === "string" ? cleanText(value, field === "label" ? 128 : 1024, count) : drop();
  if (field === "int") return Number.isSafeInteger(value) ? value : drop();
  if (field === "bool") return typeof value === "boolean" ? value : drop();
  if (field === "time") return typeof value === "string" && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,9})?Z$/.test(value) ? value : drop();
  if (field === "digest") return typeof value === "string" && /^[0-9a-f]{64}$/.test(value) ? value : drop();
  if ("enum" in field) return typeof value === "string" && field.enum.includes(value) ? value : drop();
  if ("link" in field) {
    if (typeof value !== "string") return drop();
    const ref = link(field.link, value, field.zoned === true);
    if (ref === null) count.unowned_links++;
    return ref === null ? "unowned" : ref;
  }
  if ("list" in field) {
    if (!Array.isArray(value)) return drop();
    if (value.length > field.max) count.shortened++;
    return value.slice(0, field.max).map((v: Json) => apply(field.list, v, link, count, depth + 1)).filter((v) => v !== undefined);
  }
  if (typeof value !== "object" || Array.isArray(value)) return drop();
  const out: { [key: string]: Json } = {};
  for (const [key, inner] of Object.entries(value)) {
    const rule = Object.hasOwn(field.fields, key) ? field.fields[key] : undefined;
    const kept = rule === undefined ? drop() : apply(rule, inner as Json, link, count, depth + 1);
    if (kept !== undefined) out[key] = kept;
  }
  return out;
}

export function redact(field: Field, value: Json, link: LinkOf): Redacted {
  const redaction: Redaction = { dropped: 0, shortened: 0, screened: 0, unowned_links: 0 };
  return { data: apply(field, value, link, redaction, 0) ?? null, redaction };
}

/** True when provider output repeats the credential, also in a common encoding or split by hidden characters. */
export function echoes(secret: Secret, value: unknown): boolean {
  return secret.use((raw) => {
    const bytes = Buffer.from(raw);
    // Base64 of a string inside another depends on its offset, so all three alignments are searched.
    const base64 = [0, 1, 2].map((pad) => Buffer.concat([Buffer.alloc(pad), bytes]).toString("base64").slice(pad ? pad + 1 : 0, -4));
    const forms = [raw, encodeURIComponent(raw), bytes.toString("hex"), [...raw].reverse().join(""), ...base64, ...base64.map((b) => b.replaceAll("+", "-").replaceAll("/", "_"))];
    let hay: string;
    try {
      hay = canonical(value);
    } catch {
      return true; // It cannot be searched, so it is not trusted.
    }
    const flat = hay.replace(HIDDEN, "").replace(/\\u00[01][0-9a-f]|\\[nrtbf]/g, "").toLowerCase();
    return forms.some((f) => f.length > 0 && (hay.includes(f) || flat.includes(f.toLowerCase())));
  });
}
