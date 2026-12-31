/**
 * What a posture check could not see, and why. An assessment without findings says little until this list was read.
 *
 * Each entry names one piece of evidence, how bad a finding it may hide, and where the provider would show it:
 * - `not_registered`: no operation of the connector's registry reads it. Session A would have to add one.
 * - `not_read`: an operation exists, and the inventory does not read this value with it.
 * - `withheld`: the inventory reads it and keeps only a digest, because it can name people or targets.
 * - `own_files`: the provider does not have it. It is in the project's own files.
 *
 * Paths come from the provider's public API description. None of them was called from here.
 */
import type { Assessment } from "./assess.ts";
import type { Converted } from "./from-inventory.ts";
import { type Coverage, type Items, type Section, SECTIONS, type Snapshot } from "./model.ts";
import { POINTS, RULESET, type Severity } from "./rules.ts";

export interface Source {
  readonly state: "not_registered" | "not_read" | "withheld" | "own_files";
  readonly at: string;
}
export interface Unavailable {
  readonly section: Section;
  /** The value that is missing, or `*` when the section was not read, or not completely. */
  readonly evidence: string;
  /**
   * `coverage`: the section is denied, not in the plan, absent or partial. `left_out`: something exists that could not be
   * shown. `unknown_value`: the item is there and this value is not.
   */
  readonly why: "coverage" | "left_out" | "unknown_value";
  readonly coverage: Coverage;
  readonly count: number;
  /** The most severe finding that may hide behind it. */
  readonly may_hide: Severity;
  readonly rules: readonly string[];
  readonly source: Source | null;
}

type Entry = { readonly may_hide: Severity; readonly rules: readonly string[]; readonly source: Source | null };
const entry = (may_hide: Severity, rules: string, state?: Source["state"], at?: string): Entry => ({ may_hide, rules: rules.split(" "), source: state ? { state, at: at! } : null });
const R2 = "/accounts/{account_id}/r2/buckets/{bucket_name}";
const SCRIPT = "/accounts/{account_id}/workers/scripts/{script_name}";
/** For a value whose `null` is an answer, for example a token that never ends. */
const ANSWER = null;
/** Every value that may be null. The type makes sure that none is forgotten. */
type Optional<T> = { readonly [K in keyof T as null extends T[K] ? K : never]: Entry | typeof ANSWER };
export const VALUES: { readonly [S in Section]: Optional<Items[S]> } = {
  dns: { proxied: entry("high", "dns-exposure dns-origin-leak waf-reach access-reach"), origin: entry("high", "dns-origin-leak") },
  tls: {
    mode: entry("critical", "tls-policy"), min_version: entry("high", "tls-policy"), always_https: entry("medium", "tls-policy"),
    hsts: entry("low", "tls-policy", "not_read", "/zones/{zone_id}/settings/{setting_id}"),
    certificate_days: entry("critical", "tls-policy", "not_registered", "/zones/{zone_id}/ssl/certificate_packs"),
    dns_only_enforced: entry("critical", "tls-policy waf-reach access-reach", "not_registered", "/accounts/{account_id}/dns_settings"),
  },
  waf: { enabled: entry("high", "waf-coverage waf-log-only"), log_only: entry("high", "waf-coverage waf-log-only"), hosts: entry("high", "waf-coverage", "withheld", "/zones/{zone_id}/rulesets/{ruleset_id}") },
  access: { session_hours: entry("low", "access-policy") },
  api_shield: {
    schema_action: entry("medium", "api-shield", "not_registered", "/zones/{zone_id}/api_gateway/operations/{operation_id}/schema_validation"),
    auth_action: entry("high", "api-shield", "not_registered", "/zones/{zone_id}/token_validation/rules"),
  },
  workers: { workers_dev: entry("medium", "worker-bindings", "not_registered", `${SCRIPT}/subdomain`), preview_urls: entry("medium", "worker-bindings", "not_registered", `${SCRIPT}/subdomain`) },
  storage: {
    dev_url: entry("critical", "storage-public", "not_registered", `${R2}/domains/managed`), custom_domains: entry("critical", "storage-public", "not_registered", `${R2}/domains/custom`),
    cors: entry("medium", "storage-cors", "not_registered", `${R2}/cors`), jurisdiction: entry("high", "regional-isolation binding-residency"), location_hint: ANSWER,
  },
  tokens: { expires_at: ANSWER, last_used_days: entry("low", "token-privilege"), environments: entry("high", "token-privilege"), outside: entry("critical", "token-privilege") },
  environments: {}, dependencies: { version: entry("critical", "dependency-advisory") },
}; // prettier-ignore
/** Whether the rules ask for this value of this item at all. */
const asked = (section: Section, item: Readonly<Record<string, unknown>>, name: string): boolean => {
  if (section === "dns") return ["A", "AAAA", "CNAME"].includes(String(item["type"]));
  if (["dev_url", "custom_domains", "cors"].includes(name)) return item["kind"] === "r2";
  return name !== "jurisdiction" || item["kind"] !== "kv";
};
/** The same for values inside a list of an item. */
const NESTED: Partial<Record<Section, Readonly<Record<string, readonly [list: string, entry: Entry]>>>> = {
  access: { require_mfa: ["policies", entry("medium", "access-policy", "withheld", "/accounts/{account_id}/access/policies")] },
  workers: { ref: ["bindings", entry("critical", "worker-bindings binding-residency")] },
};
const SECTION_READS: Partial<Record<Section, Source>> = { tokens: { state: "not_registered", at: "/accounts/{account_id}/tokens" }, environments: { state: "own_files", at: "the project's own configuration files" }, dependencies: { state: "own_files", at: "the project's own lockfiles" } };

const ORDER: readonly Severity[] = ["critical", "high", "medium", "low"];
const worst = (all: readonly Severity[]): Severity => ORDER.find((s) => all.includes(s)) ?? "low";
/** How bad a finding of a section can be, for the case that nothing of it was seen. */
const SECTION_HIDES: Record<Section, Severity> = { dns: "critical", tls: "critical", waf: "high", access: "critical", api_shield: "high", workers: "critical", storage: "critical", tokens: "critical", environments: "critical", dependencies: "critical" };
/** Bindings that point to nothing that could belong to somebody. */
const NO_TARGET = new Set(["secret_text", "plain_text", "other"]);

/** The most severe first. `source` is what the converter counted, if the snapshot came from an inventory. */
export function unavailable(snapshot: Snapshot, source: Converted["source"] | null = null): readonly Unavailable[] {
  const out: Unavailable[] = [];
  const rulesOf = (s: Section): string[] => RULESET.filter((r) => r.section === s || r.uses?.includes(s)).map((r) => r.id);
  for (const section of SECTIONS) {
    const { coverage, items } = snapshot.sections[section];
    const left = (source?.omitted ?? []).filter((o) => o.section === section).reduce((n, o) => n + o.count, 0);
    if (left > 0) out.push({ section, evidence: "*", why: "left_out", coverage, count: left, may_hide: SECTION_HIDES[section], rules: rulesOf(section), source: null });
    if (coverage !== "complete" && (left === 0 || coverage !== "partial")) out.push({ section, evidence: "*", why: "coverage", coverage, count: 0, may_hide: SECTION_HIDES[section], rules: rulesOf(section), source: SECTION_READS[section] ?? null });
    const count = (evidence: string, e: Entry, n: number): void => void (n > 0 && out.push({ section, evidence, why: "unknown_value", coverage, count: n, may_hide: e.may_hide, rules: e.rules, source: e.source }));
    const seen = items as readonly Readonly<Record<string, unknown>>[];
    for (const [name, e] of Object.entries(VALUES[section] as Readonly<Record<string, Entry | null>>)) if (e) count(name, e, seen.filter((i) => i[name] === null && asked(section, i, name)).length);
    if (section === "dns") count("target", entry("critical", "dns-dangling"), seen.filter((i) => POINTS.includes(String(i["type"])) && i["target"] === "unknown").length);
    for (const [name, [list, e]] of Object.entries(NESTED[section] ?? {})) count(`${list}.${name}`, e, seen.flatMap((i) => i[list] as readonly Readonly<Record<string, unknown>>[]).filter((i) => i[name] === null && !NO_TARGET.has(String(i["type"]))).length);
  }
  return out.sort((a, b) => ORDER.indexOf(a.may_hide) - ORDER.indexOf(b.may_hide) || (`${a.section} ${a.evidence} ${a.why}` < `${b.section} ${b.evidence} ${b.why}` ? -1 : 1));
}

/**
 * What a reader may conclude. `clean` needs every rule to have passed. Without findings but with gaps it is
 * `not_established`, however short the list of findings is.
 */
export function conclusion(assessment: Assessment, missing: readonly Unavailable[]): { readonly state: "findings" | "clean" | "not_established"; readonly may_hide: Severity | null } {
  const open = assessment.findings.some((f) => f.exception.state !== "active");
  const byRule = new Map(assessment.judgments.map((j) => [j.rule, j]));
  const known = assessment.judgments.length === RULESET.length && byRule.size === RULESET.length &&
    SECTIONS.every((section) => assessment.coverage.sections[section] === "complete") &&
    RULESET.every((rule) => {
      const row = byRule.get(rule.id);
      return row?.rule_version === rule.version && row.section === rule.section && row.coverage === "complete" &&
        row.unknown.length === 0 && (row.state === "pass" || row.state === "excepted");
    });
  const clean = known && missing.length === 0;
  return { state: open ? "findings" : clean ? "clean" : "not_established", may_hide: missing.length > 0 ? worst(missing.map((m) => m.may_hide)) : null };
}
