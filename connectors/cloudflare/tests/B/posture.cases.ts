/**
 * Labelled configurations. Each case changes one good configuration and lists every finding that must appear, as
 * `rule subject`. An empty list means that nothing may be reported.
 *
 * The labels were written by the author of the rules. Independent labelling and held-out cases are not_run.
 */
import { stamp } from "../../policy/shape.ts";
import type { Expected, Items, Snapshot } from "../../posture/model.ts";
import { ceiling } from "../../policy/operations.ts";
import { hex, NOW } from "./world.ts";

type M<T> = T extends readonly (infer U)[] ? M<U>[] : T extends object ? { -readonly [K in keyof T]: M<T[K]> } : T;
export type S = M<Snapshot>["sections"];
export type E = M<Expected>;
export type Refs = Readonly<Record<string, string>>;
export type Case = readonly [name: string, edit: (s: S, e: E, r: Refs) => void, expected?: readonly string[]];

const rule = (r: Refs, phase: "custom" | "ratelimit" | "managed", order: number, edit: Partial<M<Items["waf"]>> = {}): M<Items["waf"]> => ({
  ref: r["zone-a"]!, level: "zone", phase, order, action: phase === "managed" ? "execute" : "block", enabled: true, log_only: false, skips: [], hosts: [], ...edit,
});
export const TOKEN = `tok_${hex("reader token", 40)}`;

const ORIGIN = (n: number): string => `org_${hex(`origin ${n}`, 40)}`;
const zone = (s: S): S["tls"]["items"][number] => s.tls.items[0]!;

export function good(r: Refs): S {
  const read = <T>(items: T[]) => ({ coverage: "complete" as const, items });
  return {
    dns: read([
      { ref: r["dns-a"]!, name: "app.example.com", type: "CNAME", proxied: true, target: "owned", origin: ORIGIN(1) },
      { ref: r["dns-a"]!, name: "api.example.com", type: "A", proxied: true, target: "owned", origin: ORIGIN(2) },
      { ref: r["dns-a"]!, name: "example.com", type: "TXT", proxied: false, target: "unknown", origin: null },
      { ref: r["dns-a"]!, name: "admin.example.com", type: "CNAME", proxied: true, target: "owned", origin: ORIGIN(3) },
    ]),
    tls: read([{ ref: r["zone-a"]!, mode: "strict", min_version: "1.2", always_https: true, hsts: true, certificate_days: 60, dns_only_enforced: false }]),
    waf: read([rule(r, "custom", 1), rule(r, "ratelimit", 1), rule(r, "managed", 1)]),
    access: read([{ ref: r["app-a"]!, host: "admin.example.com", session_hours: 8, policies: [{ order: 1, decision: "allow", include: ["group"], require_mfa: true }] }]),
    api_shield: read([{ ref: r["zone-a"]!, operation: "GET /v1/items", state: "full", schema_action: "block", auth_action: "block" }]),
    workers: read([{ ref: r["worker-a"]!, workers_dev: false, preview_urls: false, bindings: [{ name: "JOBS", type: "queue", ref: r["queue-a"]!, owned: true }, { name: "MODE", type: "plain_text", ref: null, owned: true }] }]),
    storage: read([
      { ref: r["r2-a"]!, kind: "r2", dev_url: false, custom_domains: [], jurisdiction: "eu", location_hint: null, cors: "listed" },
      { ref: r["d1-a"]!, kind: "d1", dev_url: null, custom_domains: null, jurisdiction: "eu", location_hint: null, cors: null },
    ]),
    tokens: read([{ ref: TOKEN, role: "reader", type: "account_token", permissions: [...ceiling("reader", "dev")], scope: "listed", expires_at: stamp(NOW + 30 * 86_400), last_used_days: 1, environments: ["dev"], outside: 0 }]),
    environments: read([{ ref: r["worker-a"]!, environment: "staging", inherited: [], missing: [], unset: [], foreign: [] }]),
    dependencies: read([{ ref: r["worker-a"]!, name: "demo-router", version: "2.4.1" }]),
  };
}
export function expectation(r: Refs): E {
  return {
    contract: "gefi.cloudflare.posture-policy.v2", version: 1, owner: "demo-owner", max_age_hours: 24, dns_only: ["mail.example.com"], hosts: ["app.example.com", "api.example.com", "admin.example.com", "mail.example.com", "*.preview.example.com"],
    tls_min: "1.2", waf_phases: ["custom", "ratelimit", "managed"], waf_hosts: ["app.example.com"], access_hosts: ["admin.example.com"], public_paths: ["health.example.com"], session_hours: 24, certificate_days: 14, api_operations: ["GET /v1/items"],
    bindings: [{ worker: r["worker-a"]!, names: ["JOBS", "MODE", "API_KEY", "TOKEN_COUNT", "DB"] }], public_buckets: [], residency: "eu", token_days: 90,
    advisories: [{ id: "DEMO-2026-0001", package: "demo-router", introduced: "2.0.0", fixed: "2.4.1", severity: "high" }, { id: "DEMO-2026-0002", package: "demo-parser", introduced: "1.0.0", fixed: null, severity: "critical" }],
    exceptions: [],
  }; // prettier-ignore
}

const dns = (s: S): S["dns"]["items"][number] => s.dns.items[0]!;
const app = (s: S): S["access"]["items"][number] => s.access.items[0]!;
const worker = (s: S): S["workers"]["items"][number] => s.workers.items[0]!;
const bucket = (s: S): S["storage"]["items"][number] => s.storage.items[0]!;
const token = (s: S): S["tokens"]["items"][number] => s.tokens.items[0]!;
const env = (s: S): S["environments"]["items"][number] => s.environments.items[0]!;
const allow = (order: number, include: M<Items["access"]>["policies"][number]["include"], decision: "allow" | "deny" | "bypass" | "service_auth" = "allow") => ({ order, decision, include, require_mfa: true });

export const POSITIVE: readonly Case[] = [
  ["CNAME past the proxy", (s) => void (dns(s).proxied = false), ["dns-exposure app.example.com#CNAME", "waf-reach app.example.com"]],
  ["A record past the proxy", (s) => void (s.dns.items[1]!.proxied = false), ["dns-exposure api.example.com#A"]],
  ["AAAA record past the proxy without a proxied A record", (s) => void (s.dns.items[1] = { ...s.dns.items[1]!, type: "AAAA", proxied: false }), ["dns-exposure api.example.com#AAAA"]],
  ["wildcard that is not the listed name", (s) => void s.dns.items.push({ ...dns(s), name: "*.example.com" }), ["dns-unexpected *.example.com#CNAME"]],
  ["unlisted host", (s) => void s.dns.items.push({ ...dns(s), name: "old.example.com" }), ["dns-unexpected old.example.com#CNAME"]],
  ["unlisted host past the proxy", (s) => void s.dns.items.push({ ...dns(s), name: "old.example.com", proxied: false, origin: ORIGIN(8) }), ["dns-exposure old.example.com#CNAME", "dns-unexpected old.example.com#CNAME"]],
  ["dangling CNAME", (s) => void (dns(s).target = "missing"), ["dns-dangling app.example.com#CNAME"]],
  ["dangling DNS-only CNAME that is allowed past the proxy", (s) => void s.dns.items.push({ ...dns(s), name: "mail.example.com", proxied: false, target: "missing", origin: ORIGIN(8) }), ["dns-dangling mail.example.com#CNAME"]],
  ["subdomain handed to name servers that nobody holds", (s) => void s.dns.items.push({ ...dns(s), name: "lab.example.com", type: "NS", proxied: false, target: "missing", origin: null }), ["dns-dangling lab.example.com#NS"]],
  ["mail for a host that nobody holds", (s) => void s.dns.items.push({ ...dns(s), name: "example.com", type: "MX", proxied: false, target: "missing", origin: null }), ["dns-dangling example.com#MX"]],
  ["host behind Access that the owner allows past the proxy", (s, e) => { e.dns_only.push("admin.example.com"); s.dns.items[3]!.proxied = false; }, ["access-reach admin.example.com"]],
  ["host behind Access that only an open wildcard answers for", (s, e) => { e.dns_only.push("*.example.com"); e.hosts.push("*.example.com"); s.dns.items[3] = { ...s.dns.items[3]!, name: "*.example.com", proxied: false }; }, ["access-reach admin.example.com"]],
  ["listed public bucket with a domain that nobody listed", (s, e, r) => { e.public_buckets = [r["r2-a"]!]; bucket(s).custom_domains = ["files.example.net"]; }, ["storage-public domains"]],
  ["TLS off", (s) => void (s.tls.items[0]!.mode = "off"), ["tls-policy mode"]],
  ["flexible TLS", (s) => void (s.tls.items[0]!.mode = "flexible"), ["tls-policy mode"]],
  ["full TLS without certificate check", (s) => void (s.tls.items[0]!.mode = "full"), ["tls-policy mode"]],
  ["TLS 1.0", (s) => void (s.tls.items[0]!.min_version = "1.0"), ["tls-policy min-version"]],
  ["TLS 1.1", (s) => void (s.tls.items[0]!.min_version = "1.1"), ["tls-policy min-version"]],
  ["TLS 1.2 where 1.3 is needed", (_s, e) => void (e.tls_min = "1.3"), ["tls-policy min-version"]],
  ["no HTTPS redirect", (s) => void (s.tls.items[0]!.always_https = false), ["tls-policy always-https"]],
  ["no managed rules", (s) => void s.waf.items.pop(), ["waf-coverage app.example.com#managed"]],
  ["managed rules turned off", (s) => void (s.waf.items[2]!.enabled = false), ["waf-coverage app.example.com#managed"]],
  ["managed rules only log", (s) => void (s.waf.items[2]!.log_only = true), ["waf-coverage app.example.com#managed", "waf-log-only zone-managed-1"]],
  ["managed rules for another host", (s) => void (s.waf.items[2]!.hosts = ["api.example.com"]), ["waf-coverage app.example.com#managed"]],
  ["managed rules for subdomains of the host only", (s) => void (s.waf.items[2]!.hosts = ["*.app.example.com"]), ["waf-coverage app.example.com#managed"]],
  ["custom rule skips the managed phase", (s, _e, r) => void s.waf.items.push(rule(r, "custom", 2, { action: "skip", skips: ["managed"] })), ["waf-coverage app.example.com#managed"]],
  ["custom rule skips rate limits for this host", (s, _e, r) => void s.waf.items.push(rule(r, "custom", 9, { action: "skip", skips: ["ratelimit"], hosts: ["app.example.com"] })), ["waf-coverage app.example.com#ratelimit"]],
  ["account rule skips both later phases", (s, _e, r) => void s.waf.items.push(rule(r, "custom", 1, { level: "account", action: "skip", skips: ["ratelimit", "managed"] })), ["waf-coverage app.example.com#managed", "waf-coverage app.example.com#ratelimit"]],
  ["exception before the managed ruleset", (s, _e, r) => { s.waf.items[2]!.order = 2; s.waf.items.push(rule(r, "managed", 1, { action: "skip", skips: ["remaining"] })); }, ["waf-coverage app.example.com#managed"]],
  ["exception with the same number as the managed ruleset", (s, _e, r) => void s.waf.items.push(rule(r, "managed", 1, { action: "skip", skips: ["remaining"] })), ["waf-coverage app.example.com#managed"]],
  ["custom rule only logs", (s) => void (s.waf.items[0]!.action = "log"), ["waf-coverage app.example.com#custom"]],
  ["no rate limit", (s) => void s.waf.items.splice(1, 1), ["waf-coverage app.example.com#ratelimit"]],
  ["bypass for everyone behind an allow policy", (s) => void app(s).policies.push(allow(9, ["everyone"], "bypass")), ["access-policy admin.example.com#bypass"]],
  ["bypass for an address range", (s) => void app(s).policies.push(allow(2, ["ip"], "bypass")), ["access-policy admin.example.com#bypass"]],
  ["allow everyone", (s) => void (app(s).policies[0]!.include = ["everyone"]), ["access-policy admin.example.com#everyone"]],
  ["allow any mail address", (s) => void (app(s).policies[0]!.include = ["group", "any_email"]), ["access-policy admin.example.com#everyone"]],
  ["any service token", (s) => void app(s).policies.push(allow(2, ["any_token"], "service_auth")), ["access-policy admin.example.com#any-token-2"]],
  ["no second factor", (s) => void (app(s).policies[0]!.require_mfa = false), ["access-policy admin.example.com#mfa-1"]],
  ["long session", (s) => void (app(s).session_hours = 720), ["access-policy admin.example.com#session"]],
  ["no Access application", (s) => void (s.access.items = []), ["access-policy admin.example.com#application"]],
  ["Access application on another host", (s) => void (app(s).host = "adm.example.com"), ["access-policy admin.example.com#application"]],
  ["unregistered API operation", (s) => void (s.api_shield.items = []), ["api-shield GET /v1/items#registered"]],
  ["schema validation only logs", (s) => void (s.api_shield.items[0]!.schema_action = "log"), ["api-shield GET /v1/items#schema"]],
  ["no token validation", (s) => void (s.api_shield.items[0]!.auth_action = "none"), ["api-shield GET /v1/items#auth"]],
  ["unexpected binding", (s, _e, r) => void worker(s).bindings.push({ name: "EXTRA", type: "kv", ref: r["kv-a"]!, owned: true }), ["worker-bindings EXTRA#unexpected"]],
  ["binding to a foreign database", (s) => void worker(s).bindings.push({ name: "DB", type: "d1", ref: null, owned: false }), ["worker-bindings DB#foreign"]],
  ["secret in a plain variable", (s) => void worker(s).bindings.push({ name: "API_KEY", type: "plain_text", ref: null, owned: true }), ["worker-bindings API_KEY#plaintext"]],
  ["workers.dev address is on", (s) => void (worker(s).workers_dev = true), ["worker-bindings workers_dev#public"]],
  ["preview addresses are on", (s) => void (worker(s).preview_urls = true), ["worker-bindings preview_urls#public"]],
  ["public bucket by its development address", (s) => void (bucket(s).dev_url = true), ["storage-public public"]],
  ["public bucket by its own domain", (s) => void (bucket(s).custom_domains = ["files.example.com"]), ["storage-public public"]],
  ["listed public bucket with the development address", (s, e, r) => { e.public_buckets = [r["r2-a"]!]; bucket(s).dev_url = true; }, ["storage-public public"]],
  ["bucket with a location hint only", (s) => { bucket(s).jurisdiction = "none"; bucket(s).location_hint = "weur"; }, ["regional-isolation jurisdiction"]],
  ["database in another jurisdiction", (s) => void (s.storage.items[1]!.jurisdiction = "us"), ["regional-isolation jurisdiction"]],
  ["KV where residency is needed", (s, _e, r) => void s.storage.items.push({ ref: r["kv-a"]!, kind: "kv", dev_url: null, custom_domains: null, jurisdiction: null, location_hint: null, cors: null }), ["regional-isolation jurisdiction"]],
  ["read token that can write DNS", (s) => void token(s).permissions.push("DNS Write"), [`token-privilege ${TOKEN}#permissions`]],
  ["read token with an unknown permission", (s) => void token(s).permissions.push("Account Settings Read"), [`token-privilege ${TOKEN}#permissions`]],
  ["token for all zones", (s) => void (token(s).scope = "all_zones"), [`token-privilege ${TOKEN}#scope`]],
  ["token without expiry", (s) => void (token(s).expires_at = null), [`token-privilege ${TOKEN}#expiry`]],
  ["token that lasts a year", (s) => void (token(s).expires_at = stamp(NOW + 365 * 86_400)), [`token-privilege ${TOKEN}#expiry`]],
  ["unused token", (s) => void (token(s).last_used_days = 91), [`token-privilege ${TOKEN}#unused`]],
  ["staging uses a dev database", (s) => void (env(s).foreign = ["DB"]), ["environment-inheritance staging#foreign"]],
  ["staging lacks a binding", (s) => void (env(s).missing = ["JOBS"]), ["environment-inheritance staging#missing"]],
  ["staging inherits the public address", (s) => void (env(s).inherited = ["workers_dev"]), ["environment-inheritance staging#inherited"]],
  ["staging inherits routes and triggers", (s) => void (env(s).inherited = ["routes", "triggers"]), ["environment-inheritance staging#inherited"]],
  ["affected dependency", (s) => void (s.dependencies.items[0]!.version = "2.4.0"), ["dependency-advisory DEMO-2026-0001#demo-router"]],
  ["first affected version", (s) => void (s.dependencies.items[0]!.version = "2.0.0"), ["dependency-advisory DEMO-2026-0001#demo-router"]],
  ["affected dependency, compared as numbers", (s, e) => { e.advisories[0]!.fixed = "2.10.0"; s.dependencies.items[0]!.version = "2.9.9"; }, ["dependency-advisory DEMO-2026-0001#demo-router"]],
  ["open record with the origin of a proxied one", (s) => void s.dns.items.push({ ...dns(s), name: "mail.example.com", type: "A", proxied: false }), ["dns-origin-leak mail.example.com#A"]],
  ["open record of the WAF host next to a proxied wildcard", (s, e) => { e.waf_hosts = ["app.example.com"]; e.hosts.push("*.example.com"); s.dns.items.push({ ...dns(s), name: "*.example.com" }); dns(s).proxied = false; dns(s).origin = ORIGIN(9); }, ["dns-exposure app.example.com#CNAME", "waf-reach app.example.com"]],
  ["WAF host that only an open wildcard answers for", (s, e) => { e.dns_only.push("*.example.com"); e.hosts.push("*.example.com"); dns(s).name = "*.example.com"; dns(s).proxied = false; }, ["waf-reach app.example.com"]],
  ["proxy switched off for the account", (s) => void (zone(s).dns_only_enforced = true), ["access-reach admin.example.com", "tls-policy dns-only-enforced", "waf-reach app.example.com"]],
  ["no strict transport security", (s) => void (zone(s).hsts = false), ["tls-policy hsts"]],
  ["certificate that ends soon", (s) => void (zone(s).certificate_days = 13), ["tls-policy certificate"]],
  ["certificate that has ended", (s) => void (zone(s).certificate_days = -1), ["tls-policy certificate"]],
  ["deny for a group behind the allow", (s) => void app(s).policies.push(allow(2, ["ip"], "deny")), ["access-order admin.example.com#deny-2"]],
  ["shadow operation", (s) => void s.api_shield.items.push({ ...s.api_shield.items[0]!, operation: "GET /debug", state: "shadow", schema_action: null, auth_action: null }), ["api-shield GET /debug#unsaved"]],
  ["needed operation that was only found, not saved", (s) => void (s.api_shield.items[0]!.state = "candidate"), ["api-shield GET /v1/items#registered", "api-shield GET /v1/items#unsaved"]],
  ["binding that claims another kind of resource", (s, _e, r) => void worker(s).bindings.push({ name: "DB", type: "d1", ref: r["r2-a"]!, owned: true }), ["worker-bindings DB#foreign"]],
  ["Worker keeps data in another jurisdiction", (s, _e, r) => { s.storage.items[1]!.jurisdiction = "us"; worker(s).bindings.push({ name: "DB", type: "d1", ref: r["d1-a"]!, owned: true }); }, ["binding-residency DB#residency", "regional-isolation jurisdiction"]],
  ["bucket that any site may use", (s) => void (bucket(s).cors = "any"), ["storage-cors cors"]],
  ["token used by two environments", (s) => void (token(s).environments = ["dev", "prod"]), [`token-privilege ${TOKEN}#shared`]],
  ["token of another environment", (s) => void (token(s).environments = ["prod"]), [`token-privilege ${TOKEN}#shared`]],
  ["token that reaches another project", (s) => void (token(s).outside = 3), [`token-privilege ${TOKEN}#outside`]],
  ["staging says nothing about its preview address", (s) => void (env(s).unset = ["preview_urls"]), ["environment-inheritance staging#unset"]],
  ["dependency without a fixed version", (s) => void (s.dependencies.items[0] = { ...s.dependencies.items[0]!, name: "demo-parser", version: "9.0.0" }), ["dependency-advisory DEMO-2026-0002#demo-parser"]],
];

export const NEGATIVE: readonly Case[] = [
  ["the good configuration", () => {}],
  ["AAAA record past the proxy next to a proxied A record, which makes both proxied", (s) => void s.dns.items.push({ ...s.dns.items[1]!, type: "AAAA", proxied: false })],
  ["listed DNS-only host with an origin of its own", (s) => void s.dns.items.push({ ...dns(s), name: "mail.example.com", proxied: false, origin: ORIGIN(9) })],
  ["two proxied names with one origin", (s) => void (s.dns.items[1]!.origin = ORIGIN(1))],
  ["wildcard record that is open, next to a proxied record for the WAF host", (s, e) => { e.dns_only.push("*.example.com"); e.hosts.push("*.example.com"); s.dns.items.push({ ...dns(s), name: "*.example.com", proxied: false, origin: ORIGIN(9) }); }],
  ["certificate that ends in two weeks", (s) => void (zone(s).certificate_days = 14)],
  ["deny for a group before the allow", (s) => void (app(s).policies = [allow(1, ["ip"], "deny"), allow(2, ["group"])])],
  ["service binding to the project's own Worker", (s, e, r) => { e.bindings[0]!.names.push("SELF"); worker(s).bindings.push({ name: "SELF", type: "service", ref: r["worker-a"]!, owned: true }); }],
  ["bucket without browser access", (s) => void (bucket(s).cors = "none")],
  ["database without residency need", (s, e, r) => { e.residency = null; s.storage.items[1]!.jurisdiction = "none"; worker(s).bindings.push({ name: "DB", type: "d1", ref: r["d1-a"]!, owned: true }); }],
  ["listed DNS-only host", (s) => void s.dns.items.push({ ...dns(s), name: "mail.example.com", proxied: false, origin: ORIGIN(8) })],
  ["MX record is never proxied", (s) => void s.dns.items.push({ ...dns(s), name: "example.com", type: "MX", proxied: false })],
  ["MX record of somebody else's mail server", (s) => void s.dns.items.push({ ...dns(s), name: "example.com", type: "MX", proxied: false, target: "external" })],
  ["open wildcard next to a proxied record for the host behind Access", (s, e) => { e.dns_only.push("*.example.com"); e.hosts.push("*.example.com"); s.dns.items.push({ ...dns(s), name: "*.example.com", proxied: false, origin: ORIGIN(9) }); }],
  ["CAA record", (s) => void s.dns.items.push({ ...dns(s), name: "example.com", type: "CAA", proxied: false })],
  ["external CNAME target", (s) => void (dns(s).target = "external")],
  ["listed wildcard", (s) => void s.dns.items.push({ ...dns(s), name: "*.preview.example.com" })],
  ["missing target of a TXT record", (s) => void (s.dns.items[2]!.target = "missing")],
  ["no DNS records at all", (s) => void (s.dns.items = [])],
  ["TLS 1.3", (s) => void (s.tls.items[0]!.min_version = "1.3")],
  ["TLS 1.3 where 1.3 is needed", (s, e) => { s.tls.items[0]!.min_version = "1.3"; e.tls_min = "1.3"; }],
  ["two zones", (s) => void s.tls.items.push({ ...s.tls.items[0]! })],
  ["managed rules for the host by name", (s) => void (s.waf.items[2]!.hosts = ["app.example.com"])],
  ["managed rules for the host by wildcard", (s) => void (s.waf.items[2]!.hosts = ["*.example.com"])],
  ["managed rules at the account", (s) => void (s.waf.items[2]!.level = "account")],
  ["exception after the managed ruleset", (s, _e, r) => void s.waf.items.push(rule(r, "managed", 2, { action: "skip", skips: ["remaining"] }))],
  ["blocking rule that also names a phase to skip", (s, _e, r) => void s.waf.items.push(rule(r, "custom", 2, { action: "block", skips: ["managed"] }))],
  ["exception for another host", (s, _e, r) => { s.waf.items[2]!.order = 2; s.waf.items.push(rule(r, "managed", 1, { action: "skip", skips: ["remaining"], hosts: ["api.example.com"] })); }],
  ["skip rule that is turned off", (s, _e, r) => void s.waf.items.push(rule(r, "custom", 2, { action: "skip", skips: ["managed"], enabled: false }))],
  ["skip of rate limits for another host", (s, _e, r) => void s.waf.items.push(rule(r, "custom", 2, { action: "skip", skips: ["ratelimit"], hosts: ["api.example.com"] }))],
  ["skip of the remaining custom rules, after the custom rule", (s, _e, r) => void s.waf.items.push(rule(r, "custom", 2, { action: "skip", skips: ["remaining"] }))],
  ["zone exception does not reach the account ruleset", (s, _e, r) => { s.waf.items[2]!.level = "account"; s.waf.items.push(rule(r, "managed", 1, { action: "skip", skips: ["remaining"] })); }],
  ["account exception does not reach the zone ruleset", (s, _e, r) => void s.waf.items.push(rule(r, "managed", 1, { level: "account", action: "skip", skips: ["remaining"] }))],
  ["extra rule that only logs", (s, _e, r) => void s.waf.items.push(rule(r, "custom", 2, { action: "log" }))],
  ["logging ruleset that is turned off", (s, _e, r) => void s.waf.items.push(rule(r, "managed", 2, { log_only: true, enabled: false }))],
  ["challenge instead of block", (s) => void (s.waf.items[0]!.action = "challenge")],
  ["phase that the owner does not need", (s, e) => { s.waf.items.splice(1, 1); e.waf_phases = ["custom", "managed"]; }],
  ["two groups", (s) => void app(s).policies.push(allow(2, ["group", "email"]))],
  ["deny for everyone", (s) => void app(s).policies.push(allow(2, ["everyone"], "deny"))],
  ["named service token", (s) => void app(s).policies.push({ ...allow(2, ["token"], "service_auth"), require_mfa: false })],
  ["public path that the owner lists", (s) => void s.access.items.push({ ...app(s), host: "health.example.com", policies: [allow(1, ["everyone"], "bypass")] })],
  ["wildcard application", (s) => void (app(s).host = "*.example.com")],
  ["application by domain of the mail address", (s) => void (app(s).policies[0]!.include = ["domain"])],
  ["session at the limit", (s) => void (app(s).session_hours = 24)],
  ["extra API operation that blocks", (s) => void s.api_shield.items.push({ ...s.api_shield.items[0]!, operation: "POST /v1/items" })],
  ["no Worker", (s) => void (s.workers.items = [])],
  ["name with TOKEN that is a counter setting", (s) => void worker(s).bindings.push({ name: "TOKEN_COUNT", type: "other", ref: null, owned: true })],
  ["secret stored as a secret", (s) => void worker(s).bindings.push({ name: "API_KEY", type: "secret_text", ref: null, owned: true })],
  ["listed database binding", (s, _e, r) => void worker(s).bindings.push({ name: "DB", type: "d1", ref: r["d1-a"]!, owned: true })],
  ["missing optional binding", (s) => void worker(s).bindings.pop()],
  ["listed public bucket with its own domain", (s, e, r) => { e.public_buckets = [r["r2-a"]!]; e.hosts.push("files.example.com"); bucket(s).custom_domains = ["files.example.com"]; }],
  ["private bucket next to it", (s) => void s.storage.items.push({ ...bucket(s) })],
  ["no residency need", (s, e) => { e.residency = null; bucket(s).jurisdiction = "none"; }],
  ["KV without residency need", (s, e, r) => { e.residency = null; s.storage.items.push({ ref: r["kv-a"]!, kind: "kv", dev_url: null, custom_domains: null, jurisdiction: null, location_hint: null, cors: null }); }],
  ["location hint next to the jurisdiction", (s) => void (bucket(s).location_hint = "weur")],
  ["token with fewer permissions", (s) => void (token(s).permissions = ["DNS Read"])],
  ["user token", (s) => void (token(s).type = "user_token")],
  ["token at the longest life", (s) => void (token(s).expires_at = stamp(NOW + 90 * 86_400))],
  ["token used 90 days ago", (s) => void (token(s).last_used_days = 90)],
  ["write token with write permissions", (s) => { token(s).role = "dev_writer"; token(s).permissions = ["Workers Scripts Write"]; }],
  ["environment that inherits only its triggers", (s) => void (env(s).inherited = ["triggers"])],
  ["no other environment", (s) => void (s.environments.items = [])],
  ["later version than the fix", (s) => void (s.dependencies.items[0]!.version = "2.10.0")],
  ["earlier version than the fault", (s) => void (s.dependencies.items[0]!.version = "1.99.99")],
  ["other package with a similar name", (s) => void (s.dependencies.items[0] = { ...s.dependencies.items[0]!, name: "demo-router-core", version: "2.1.0" })],
];
