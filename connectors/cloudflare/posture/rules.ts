/**
 * The deterministic checks. A rule looks at one section and gives a verdict for each item.
 *
 * Sources for the behaviour of the platform, read on 2026-12-24 in developers.cloudflare.com:
 * - cloudflare-one/access-controls/policies: Bypass and Service Auth run before Allow and Block, whatever their order.
 * - waf/managed-rules, waf/custom-rules/skip/options, waf/feature-interoperability: phases run custom, rate limit,
 *   managed. A skip acts only on what comes after it. Account rules run before zone rules in each phase.
 * - r2/reference/data-location, d1/configuration/data-location: a jurisdiction is a guarantee, a location hint is not.
 *   data-localization/compatibility: KV has no jurisdiction.
 * - workers/wrangler/environments: bindings, vars and secrets are not inherited. Most other keys are.
 */
import { ceiling } from "../policy/operations.ts";
import type { Json } from "../policy/canonical.ts";
import { type Env, seconds } from "../policy/shape.ts";
import type { Expected, Items, Section, Snapshot } from "./model.ts";

export type Severity = "critical" | "high" | "medium" | "low";
export interface Verdict {
  readonly subject: string;
  readonly ref: string | null;
  /** `unknown`: this item could not be judged. */
  readonly state: "ok" | "fail" | "unknown";
  readonly severity: Severity;
  /** `high`: read directly from the setting. `medium`: inferred, for example from a name. */
  readonly confidence: "high" | "medium";
  readonly observed: Json;
  readonly expected: string;
  readonly fix: string;
  readonly verify: string;
}
export interface Context {
  readonly expected: Expected;
  readonly snapshot: Snapshot;
  readonly environment: Env;
  readonly now: number;
}
export interface Rule<S extends Section = Section> {
  readonly id: string;
  readonly version: number;
  readonly section: S;
  readonly check: (items: readonly Items[S][], context: Context) => Verdict[];
  /** Things that must exist. Only asked when the section was read completely. */
  readonly missing?: (items: readonly Items[S][], context: Context) => Verdict[];
}

type Made = Omit<Verdict, "state" | "confidence"> & Partial<Pick<Verdict, "confidence">>;
/** null: the value was not observed. */
const judge = (bad: boolean | null, v: Made): Verdict => ({ confidence: "high", ...v, state: bad === null ? "unknown" : bad ? "fail" : "ok" });
const define = <S extends Section>(rule: Rule<S>): Rule => rule as unknown as Rule;

/** `*.example.com` covers one or more labels before the domain, but not the domain itself. */
export function covers(pattern: string, host: string): boolean {
  return pattern === host || (pattern.startsWith("*.") && host.endsWith(pattern.slice(1)) && host.length > pattern.length - 1);
}
const versionOf = (v: string): number[] => v.split(".").map(Number);
export function before(a: string, b: string): boolean {
  const [x, y] = [versionOf(a), versionOf(b)];
  const i = x.findIndex((n, k) => n !== y[k]);
  return i >= 0 && x[i]! < y[i]!;
}

type Waf = Items["waf"];
const PHASES = ["custom", "ratelimit", "managed"] as const;
const place = (r: Waf): number => PHASES.indexOf(r.phase) * 1e6 + (r.level === "zone" ? 1e5 : 0) + r.order;

/** How one host is protected in one phase. null: a rule that matters could not be understood. */
function protectedBy(phase: Waf["phase"], host: string, rules: readonly Waf[]): boolean | null {
  let unsure = false;
  const applies = (r: Waf): boolean => r.enabled !== false && (r.hosts === null || r.hosts.length === 0 || r.hosts.some((h) => covers(h, host)));
  const doubtful = (r: Waf): boolean => r.hosts === null || r.enabled === null;
  for (const r of rules.filter((x) => x.phase === phase && x.action !== "skip" && x.action !== "log" && x.log_only !== true && applies(x))) {
    const skips = rules.filter((s) => {
      if (s.action !== "skip" || !applies(s) || place(s) >= place(r)) return false;
      if (s.phase !== phase) return phase !== "custom" && s.skips.includes(phase);
      return s.skips.includes("remaining") && s.level === r.level; // It does not reach the other level.
    });
    // A skip that names no host reaches every request. One that names a host may still depend on a path.
    if (skips.some((s) => !doubtful(s))) continue;
    if (skips.length > 0 || doubtful(r) || r.log_only === null) unsure = true;
    else return true;
  }
  return unsure ? null : false;
}

const SECRET_NAME = /(?:^|_)(?:SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY|API_KEY|CREDENTIALS?)(?:_|$)/i;
const openTo = (include: readonly string[]): boolean => include.some((i) => i === "everyone" || i === "any_email");

export const RULESET: readonly Rule[] = [
  define({
    id: "dns-exposure", version: 1, section: "dns",
    check: (items, { expected }) => items.filter((r) => ["A", "AAAA", "CNAME"].includes(r.type)).map((r) =>
      judge(expected.dns_only.some((h) => h === r.name) ? false : r.proxied === null ? null : !r.proxied, {
        subject: `${r.name}#${r.type}`, ref: r.ref, severity: "high", observed: { name: r.name, type: r.type, proxied: r.proxied }, expected: "The record is proxied, or the owner lists it as DNS only.",
        fix: "Turn the proxy on for this record.", verify: "Read the record again and see that it is proxied.",
      })),
  }),
  define({
    id: "dns-dangling", version: 1, section: "dns",
    check: (items) => items.filter((r) => r.type === "CNAME").map((r) =>
      judge(r.target === "unknown" ? null : r.target === "missing", {
        subject: `${r.name}#${r.type}`, ref: r.ref, severity: "critical", observed: { name: r.name, target: r.target }, expected: "The target of the record exists.",
        fix: "Remove the record, or create its target again.", verify: "Read the record and its target again.",
      })),
  }),
  define({
    id: "dns-unexpected", version: 1, section: "dns",
    check: (items, { expected }) => items.filter((r) => ["A", "AAAA", "CNAME"].includes(r.type)).map((r) =>
      judge(!expected.hosts.includes(r.name), {
        subject: `${r.name}#${r.type}`, ref: r.ref, severity: "medium", observed: { name: r.name, type: r.type }, expected: "The owner lists every public host name.",
        fix: "Add the name to the expected list, or remove the record.", verify: "Compare all records with the expected list again.",
      })),
  }),
  define({
    id: "tls-policy", version: 1, section: "tls",
    check: (items, { expected }) => items.flatMap((z) => [
      judge(z.mode === null ? null : z.mode !== "strict", { subject: "mode", ref: z.ref, severity: z.mode === "off" || z.mode === "flexible" ? "critical" : "medium", observed: { mode: z.mode }, expected: "Encryption to the origin checks its certificate (strict).", fix: "Set the encryption mode to strict after the origin has a valid certificate.", verify: "Read the mode again, and check that the origin answers." }),
      judge(z.min_version === null ? null : Number(z.min_version) < Number(expected.tls_min), { subject: "min-version", ref: z.ref, severity: "high", observed: { min_version: z.min_version }, expected: `At least TLS ${expected.tls_min}.`, fix: `Set the minimum version to ${expected.tls_min}.`, verify: "Read the minimum version again." }),
      judge(z.always_https === null ? null : !z.always_https, { subject: "always-https", ref: z.ref, severity: "medium", observed: { always_https: z.always_https }, expected: "HTTP requests are redirected to HTTPS.", fix: "Turn on the redirect to HTTPS.", verify: "Read the setting again." }),
    ]),
  }),
  define({
    id: "waf-coverage", version: 1, section: "waf",
    check: () => [],
    missing: (items, { expected }) => expected.waf_hosts.flatMap((host) => expected.waf_phases.map((phase) => {
      const covered = protectedBy(phase, host, items);
      return judge(covered === null ? null : !covered, {
        subject: `${host}#${phase}`, ref: null, severity: phase === "managed" ? "high" : "medium", observed: { host, phase, rules: items.filter((r) => r.phase === phase).length }, expected: `An active ${phase} rule protects this host, and no earlier rule skips it.`,
        fix: "Add the rule for this host, or narrow the rule that skips it.", verify: "Read the rules of all phases again, account and zone.",
      });
    })),
  }),
  define({
    id: "waf-log-only", version: 1, section: "waf",
    check: (items) => items.filter((r) => r.action === "execute").map((r) =>
      judge(r.enabled === false ? false : r.log_only, {
        subject: `${r.level}-${r.phase}-${r.order}`, ref: r.ref, severity: "medium", observed: { action: r.action, log_only: r.log_only }, expected: "A deployed ruleset acts on what it finds.",
        fix: "Remove the override that only logs, after its events were reviewed.", verify: "Read the ruleset and its overrides again.",
      })),
  }),
  define({
    id: "access-policy", version: 1, section: "access",
    check: (items, { expected }) => items.flatMap((app) => {
      const open = expected.public_paths.includes(app.host);
      const reach = app.policies.filter((p) => p.decision === "bypass" || p.decision === "allow");
      const bypass = reach.filter((p) => p.decision === "bypass");
      const wide = reach.filter((p) => p.decision === "allow" && openTo(p.include)); // An earlier deny may narrow it, so a person decides.
      return [
        judge(!open && bypass.length > 0, { subject: `${app.host}#bypass`, ref: app.ref, severity: bypass.some((p) => p.include.includes("everyone")) ? "critical" : "high", observed: { host: app.host, bypass_orders: bypass.map((p) => p.order) }, expected: "No bypass policy. It runs before every other policy and is not logged.", fix: "Remove the bypass policy, or use Service Auth.", verify: "Read all policies of the application again." }),
        judge(!open && wide.length > 0, { subject: `${app.host}#everyone`, ref: app.ref, severity: "critical", observed: { host: app.host, allow_orders: wide.map((p) => p.order) }, expected: "An allow policy names groups or people.", fix: "Replace the open selector with a group.", verify: "Read all policies of the application again." }),
        ...app.policies.filter((p) => p.decision === "allow" && !open).map((p) => judge(p.require_mfa === null ? null : !p.require_mfa, { subject: `${app.host}#mfa-${p.order}`, ref: app.ref, severity: "medium", observed: { host: app.host, order: p.order, require_mfa: p.require_mfa }, expected: "Allow policies need a second factor.", fix: "Require multi-factor authentication.", verify: "Read all policies of the application again." })),
        ...app.policies.filter((p) => p.decision === "service_auth" && p.include.includes("any_token")).map((p) => judge(true, { subject: `${app.host}#any-token-${p.order}`, ref: app.ref, severity: "high", observed: { host: app.host, include: p.include }, expected: "Service Auth names its tokens.", fix: "List the allowed service tokens.", verify: "Read all policies of the application again." })),
        judge(app.session_hours === null ? null : app.session_hours > expected.session_hours, { subject: `${app.host}#session`, ref: app.ref, severity: "low", observed: { session_hours: app.session_hours }, expected: `Sessions last at most ${expected.session_hours} hours.`, fix: "Shorten the session.", verify: "Read the application again." }),
      ];
    }),
    missing: (items, { expected }) => expected.access_hosts.map((host) => judge(!items.some((a) => covers(a.host, host)), { subject: `${host}#application`, ref: null, severity: "critical", observed: { host, applications: items.length }, expected: "An Access application protects this host.", fix: "Create the application with a group policy.", verify: "Read all applications again." })),
  }),
  define({
    id: "api-shield", version: 1, section: "api_shield",
    check: (items) => items.flatMap((o) => (["schema_action", "auth_action"] as const).map((key) => judge(o[key] === null ? null : o[key] !== "block", { subject: `${o.operation}#${key.replace("_action", "")}`, ref: o.ref, severity: key === "auth_action" ? "high" : "medium", observed: { operation: o.operation, [key]: o[key] }, expected: "Requests that fail validation are blocked.", fix: "Set the action to block after the logged events were reviewed.", verify: "Read the operation again." }))),
    missing: (items, { expected }) => expected.api_operations.map((operation) => judge(!items.some((o) => o.operation === operation), { subject: `${operation}#registered`, ref: null, severity: "medium", observed: { operation }, expected: "The operation is registered.", fix: "Add the operation and its schema.", verify: "Read all operations again." })),
  }),
  define({
    id: "worker-bindings", version: 1, section: "workers",
    check: (items, { expected }) => items.flatMap((w) => {
      const allowed = expected.bindings.find((b) => b.worker === w.ref)?.names;
      return [
        ...w.bindings.flatMap((b) => [
          judge(allowed === undefined ? null : !allowed.includes(b.name), { subject: `${b.name}#unexpected`, ref: w.ref, severity: "high", observed: { name: b.name, type: b.type }, expected: "The owner lists every binding of this Worker.", fix: "Remove the binding, or add it to the expected list.", verify: "Read the bindings of the deployed version again." }),
          ...(b.type === "plain_text" ? [judge(SECRET_NAME.test(b.name), { subject: `${b.name}#plaintext`, ref: w.ref, severity: "high", confidence: "medium" as const, observed: { name: b.name, type: b.type }, expected: "Secrets are stored as secrets, not as plain variables.", fix: "Store the value as a secret, and rotate it.", verify: "Read the binding type again." })] : []),
          ...(["d1", "r2", "kv", "queue", "service"].includes(b.type) ? [judge(!b.owned, { subject: `${b.name}#foreign`, ref: w.ref, severity: "critical", observed: { name: b.name, type: b.type, owned: b.owned }, expected: "Every bound resource belongs to this project and environment.", fix: "Bind the project's own resource.", verify: "Read the binding again and resolve its target." })] : []),
        ]),
        ...(["workers_dev", "preview_urls"] as const).map((key) => judge(w[key], { subject: `${key}#public`, ref: w.ref, severity: "medium", observed: { [key]: w[key] }, expected: "The Worker is reachable only by its routes, where WAF and Access apply.", fix: `Turn ${key} off.`, verify: "Read the Worker's settings again." })),
      ];
    }),
  }),
  define({
    id: "storage-public", version: 1, section: "storage",
    check: (items, { expected }) => items.filter((s) => s.kind === "r2").map((s) => judge(expected.public_buckets.includes(s.ref) ? s.dev_url : s.dev_url || (s.custom_domains?.length ?? 0) > 0 ? true : s.dev_url === null || s.custom_domains === null ? null : false, { subject: "public", ref: s.ref, severity: "critical", observed: { dev_url: s.dev_url, custom_domains: s.custom_domains?.length ?? null }, expected: "The bucket is private. A bucket that the owner lists as public uses its own domain, not the development address.", fix: "Turn public access off.", verify: "Read the public access and the domains of the bucket again." })),
  }),
  define({
    id: "token-privilege", version: 1, section: "tokens",
    check: (items, { expected, environment, now }) => items.flatMap((t) => {
      const allowed = ceiling(t.role, environment);
      const extra = t.permissions.filter((p) => !allowed.has(p));
      const days = t.expires_at === null ? null : Math.ceil((seconds(t.expires_at) - now) / 86_400);
      return [
        judge(extra.length > 0, { subject: `${t.ref}#permissions`, ref: null, severity: "critical", observed: { role: t.role, extra }, expected: "The token holds only permissions that its role may have.", fix: "Issue a new token with the listed permissions of its role, then withdraw this one.", verify: "Read the token's policies again." }),
        judge(t.scope !== "listed", { subject: `${t.ref}#scope`, ref: null, severity: "high", observed: { scope: t.scope }, expected: "The token names its account and zones.", fix: "Issue a new token for the listed zones, then withdraw this one.", verify: "Read the token's policies again." }),
        judge(days === null || days > expected.token_days, { subject: `${t.ref}#expiry`, ref: null, severity: "medium", observed: { days_left: days }, expected: `The token expires within ${expected.token_days} days.`, fix: "Issue a new token with an expiry.", verify: "Read the token's expiry again." }),
        judge(t.last_used_days === null ? null : t.last_used_days > 90, { subject: `${t.ref}#unused`, ref: null, severity: "low", observed: { last_used_days: t.last_used_days }, expected: "Tokens that nobody uses are withdrawn.", fix: "Withdraw the token.", verify: "List the tokens again." }),
      ];
    }),
  }),
  define({
    id: "regional-isolation", version: 1, section: "storage",
    check: (items, { expected }) => (expected.residency === null ? [] : items).map((s) => judge(s.kind === "kv" ? true : s.jurisdiction === null ? null : s.jurisdiction !== expected.residency, { subject: "jurisdiction", ref: s.ref, severity: "high", observed: { kind: s.kind, jurisdiction: s.jurisdiction, location_hint: s.location_hint }, expected: `The store is bound to the jurisdiction ${expected.residency}. A location hint is not a guarantee.`, fix: "Create a store with the jurisdiction and move the data. It cannot be set later, and KV does not offer it.", verify: "Read the jurisdiction of the new store and see that the old one is no longer bound." })),
  }),
  define({
    id: "environment-inheritance", version: 1, section: "environments",
    check: (items) => items.flatMap((e) => [
      judge(e.foreign.length > 0, { subject: `${e.environment}#foreign`, ref: e.ref, severity: "critical", observed: { environment: e.environment, foreign: e.foreign }, expected: "An environment uses no resource of another environment.", fix: "Give the environment its own resources.", verify: "Resolve every binding of the environment again." }),
      judge(e.missing.length > 0, { subject: `${e.environment}#missing`, ref: e.ref, severity: "medium", observed: { environment: e.environment, missing: e.missing }, expected: "Every binding is declared for each environment, because bindings are not inherited.", fix: "Declare the bindings for this environment.", verify: "Build the configuration for this environment again." }),
      judge(e.inherited.some((k) => k !== "triggers"), { subject: `${e.environment}#inherited`, ref: e.ref, severity: "high", observed: { environment: e.environment, inherited: e.inherited }, expected: "Public addresses, routes and the account are set for each environment.", fix: "Set the listed keys for this environment.", verify: "Build the configuration for this environment again." }),
    ]),
  }),
  define({
    id: "dependency-advisory", version: 1, section: "dependencies",
    check: (items, { expected }) => items.flatMap((d) => expected.advisories.filter((a) => a.package === d.name).map((a) => judge(d.version === null ? null : !before(d.version, a.introduced) && (a.fixed === null || before(d.version, a.fixed)), { subject: `${a.id}#${d.name}`, ref: d.ref, severity: a.severity, observed: { package: d.name, version: d.version, status: d.version === null ? "unknown" : before(d.version, a.introduced) ? "not_affected" : a.fixed !== null && !before(d.version, a.fixed) ? "fixed" : "affected" }, expected: a.fixed === null ? "The package is not used while no fixed version exists." : `Version ${a.fixed} or later.`, fix: a.fixed === null ? "Replace the package." : `Update to ${a.fixed} or later.`, verify: "Read the exact version from the new lockfile." }))),
  }),
];
