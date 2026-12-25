/**
 * The input of a posture check: what was observed, how completely, and what the owner expects.
 *
 * A snapshot holds references, never provider IDs. `null` means "could not be observed". It is never read as good.
 */
import { closed, DIGEST, ENV, int, list, NAME, names, nullable, type Of, oneOf, text, time, bool, type Shape } from "../policy/shape.ts";
import { REF } from "../identity/profile.ts";
import { ROLES } from "../policy/operations.ts";

const HOST = text(/^(?:\*\.)?(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$/);
const WORD = text(/^[A-Za-z0-9_@./:*#-][A-Za-z0-9_@./:*# -]{0,127}$/);
const VERSION = text(/^\d{1,6}\.\d{1,6}\.\d{1,6}$/);
const REGION = oneOf("eu", "us", "fedramp");
const seen = nullable;

export const COVERAGE = ["complete", "partial", "denied", "unentitled", "absent"] as const;
export type Coverage = (typeof COVERAGE)[number];

const ITEMS = {
  dns: closed({ ref: REF, name: HOST, type: oneOf("A", "AAAA", "CNAME", "TXT", "MX", "NS", "SRV", "CAA"), proxied: seen(bool), target: oneOf("owned", "external", "missing", "unknown"),
    /** Keyed digest of the record's content, to compare two records without showing an address. */
    origin: nullable(text(/^org_[0-9a-f]{40}$/)) }),
  tls: closed({ ref: REF, mode: seen(oneOf("off", "flexible", "full", "strict")), min_version: seen(oneOf("1.0", "1.1", "1.2", "1.3")), always_https: seen(bool), hsts: seen(bool),
    /** Days until the certificate at the edge ends. Below zero: it has ended. */
    certificate_days: seen(int(-10_000, 10_000)),
    /** The switch of the account that answers for every proxied record with its origin. */
    dns_only_enforced: seen(bool) }),
  waf: closed({
    ref: REF,
    level: oneOf("account", "zone"),
    phase: oneOf("custom", "ratelimit", "managed"),
    order: int(1, 10_000),
    action: oneOf("block", "challenge", "log", "skip", "execute"),
    enabled: seen(bool),
    /** For `execute`: whether the ruleset was overridden to log only. */
    log_only: seen(bool),
    skips: names(oneOf("ratelimit", "managed", "remaining"), 3),
    /** Host names in the rule's expression. `null`: it could not be understood. An empty list means every host. */
    hosts: seen(names(HOST, 200)),
  }),
  access: closed({
    ref: REF,
    host: HOST,
    session_hours: seen(int(0, 8760)),
    policies: list(closed({ order: int(1, 1000), decision: oneOf("allow", "deny", "bypass", "service_auth"), include: names(oneOf("everyone", "any_email", "any_token", "group", "domain", "email", "ip", "token"), 8, 1), require_mfa: seen(bool) }), 50),
  }),
  api_shield: closed({ ref: REF, operation: WORD, state: oneOf("full", "candidate", "shadow"), schema_action: seen(oneOf("block", "log", "none")), auth_action: seen(oneOf("block", "log", "none")) }),
  workers: closed({
    ref: REF,
    workers_dev: seen(bool),
    preview_urls: seen(bool),
    bindings: list(closed({ name: WORD, type: oneOf("d1", "r2", "kv", "queue", "service", "secret_text", "plain_text", "other"), ref: nullable(REF), owned: bool }), 200),
  }),
  storage: closed({ ref: REF, kind: oneOf("r2", "d1", "kv"), dev_url: seen(bool), custom_domains: seen(names(HOST, 50)), jurisdiction: seen(oneOf("eu", "us", "fedramp", "none")), location_hint: nullable(WORD),
    /** Origins that a browser may use the bucket from. */
    cors: seen(oneOf("none", "listed", "any")) }),
  tokens: closed({ ref: text(/^tok_[0-9a-f]{40}$/), role: oneOf(...ROLES), type: oneOf("account_token", "user_token"), permissions: names(WORD, 200), scope: oneOf("listed", "all_zones", "all_accounts"), expires_at: nullable(time), last_used_days: seen(int(0, 100_000)),
    /** Environments that use this token. */
    environments: seen(names(ENV, 3)),
    /** How many resources it reaches that this project does not own. */
    outside: seen(int(0, 1_000_000)) }),
  environments: closed({ ref: REF, environment: ENV, inherited: names(oneOf("workers_dev", "preview_urls", "routes", "triggers", "account_id"), 5), missing: names(WORD, 200),
    /** Keys that decide who can reach the Worker and that are set nowhere, so an earlier setting or a default stays. */
    unset: names(oneOf("workers_dev", "preview_urls"), 2), foreign: names(WORD, 200) }),
  dependencies: closed({ ref: REF, name: text(/^(?:@[a-z0-9-~][a-z0-9-._~]*\/)?[a-z0-9-~][a-z0-9-._~]*$/), version: nullable(VERSION) }),
};
export type Items = { readonly [K in keyof typeof ITEMS]: Of<(typeof ITEMS)[K]> };
export type Section = keyof Items;
export const SECTIONS = Object.keys(ITEMS) as Section[];

const section = <T>(item: Shape<T>) => closed({ coverage: oneOf(...COVERAGE), items: list(item, 5000) });
const SECTION_SHAPES = Object.fromEntries(SECTIONS.map((s) => [s, section(ITEMS[s] as Shape<unknown>)])) as { [K in Section]: Shape<{ readonly coverage: Coverage; readonly items: readonly Items[K][] }> };

export const SNAPSHOT = closed({ contract: oneOf("gefi.cloudflare.posture-snapshot.v2"), project: NAME, environment: ENV, profile_digest: DIGEST, taken_at: time, sections: closed(SECTION_SHAPES) });
export type Snapshot = Of<typeof SNAPSHOT>;

/** What the owner expects. It is versioned, and its digest is part of every result. */
export const EXPECTED = closed({
  contract: oneOf("gefi.cloudflare.posture-policy.v2"),
  version: int(1, 1_000_000),
  owner: NAME,
  max_age_hours: int(1, 720),
  dns_only: names(HOST, 200), // records that may point past the proxy
  hosts: names(HOST, 500), // every host name that should exist
  tls_min: oneOf("1.2", "1.3"),
  waf_phases: names(oneOf("custom", "ratelimit", "managed"), 3),
  waf_hosts: names(HOST, 500),
  access_hosts: names(HOST, 500),
  public_paths: names(HOST, 50), // Access applications that may be open to everyone
  session_hours: int(1, 720),
  certificate_days: int(1, 90), // a certificate must last at least this long
  api_operations: names(WORD, 2000),
  bindings: list(closed({ worker: REF, names: names(WORD, 200) }), 500),
  public_buckets: list(REF, 200),
  residency: nullable(REGION),
  token_days: int(1, 366),
  advisories: list(closed({ id: text(/^[A-Z]{2,8}-[A-Za-z0-9-]{4,40}$/), package: WORD, introduced: VERSION, fixed: nullable(VERSION), severity: oneOf("critical", "high", "medium", "low") }), 5000),
  /** `ref` is the one resource that is excepted, or null for a finding about none. */
  exceptions: list(closed({ rule: NAME, ref: nullable(text(/^(?:ref|tok)_[0-9a-f]{40}$/)), subject: text(/^[A-Za-z0-9_@./:*# -]{1,128}$/), approved_by: NAME, reason: text(/^[\p{L}\p{N}][\p{L}\p{N} ,.()-]{0,199}$/u), expires_at: time }), 500),
});
export type Expected = Of<typeof EXPECTED>;
