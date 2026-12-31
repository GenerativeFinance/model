/**
 * Makes the input of a posture check from Session C's inventory snapshot.
 *
 * The inventory answers "what exists", and leaves out on purpose what could identify people or targets. So some
 * questions of the rules have no answer in it. Each of those becomes `null`, "could not be observed". What cannot be
 * shown at all is left out, counted in `omitted`, and its section is at most `partial`. A rule then says
 * `not_assessed`. Nothing here ever turns silence into a good value.
 *
 * Never observed by the inventory, whatever its coverage: the days a certificate has left, API operations that nobody
 * saved, tokens. Read only by later readers, and `null` where the field is not there: hosts of WAF rules, overrides that
 * only log, HSTS, preview URLs, public addresses, domains and CORS of buckets, and targets of CNAME records.
 */
import type { Profile, References } from "../identity/profile.ts";
import type { shortfalls } from "../inventory/coverage.ts";
import type { refFor } from "../inventory/identity.ts";
import type { Snapshot as Inventory, verifySnapshot } from "../inventory/snapshot.ts";
import type { Ref, ResourceKind, ResourceNode } from "../inventory/types.ts";
import { digest, sha256 } from "../policy/canonical.ts";
import type { Kind } from "../policy/operations.ts";
import { codeOf, Denied } from "../policy/reasons.ts";
import { type Assessment, assess } from "./assess.ts";
import { type Coverage, type Items, type Section, SECTIONS, SNAPSHOT, type Snapshot } from "./model.ts";

/** Session C's own functions. The host passes them in, so that its rules decide what a sound inventory is. */
export interface InventoryRules {
  readonly verifySnapshot: typeof verifySnapshot;
  readonly shortfalls: typeof shortfalls;
  readonly refFor: typeof refFor;
}
/** How the inventory's scope names the account and the zones of this profile. */
export interface InventoryNames {
  readonly account: string;
  /** From the zone alias of the profile to that of the inventory. */
  readonly zones: Readonly<Record<string, string>>;
}
export interface Omission {
  readonly section: Section;
  readonly why: "not_in_profile" | "not_representable" | "not_read";
  readonly count: number;
}
export interface Converted {
  readonly snapshot: Snapshot;
  readonly source: { readonly digest: string; readonly integration: "mock" | "live"; readonly omitted: readonly Omission[] };
}

const LOGS: Readonly<Record<string, boolean>> = { logs_only: true, acts: false };
const SKIPS = { http_ratelimit: "ratelimit", http_request_firewall_managed: "managed", current: "remaining" } as const;
/** What a skip leaves out. One that is unknown, or that names anything that the rules cannot express, may leave out all. */
function skips(effect: string | undefined): Item<"waf">["skips"] | null {
  const named = effect?.startsWith("skips:") ? effect.slice(6).split(",").map((phase) => pick(phase, SKIPS)) : [null];
  return named.every((s) => s !== null) ? [...new Set(named)].sort() : null;
}

/** Whether browsers are told to stay on HTTPS. An age of zero tells them to forget it. */
function strict(hsts: readonly string[] | null): boolean | null {
  if (hsts?.[0] === "disabled") return false;
  const age = hsts?.[0] === "enabled" ? hsts.map((s) => /^max_age=(\d{1,12})$/.exec(s)?.[1]).find((s) => s !== undefined) : undefined;
  return age === undefined ? null : Number(age) > 0;
}
/** The hosts that a rule covers whole. `within:` covers only some of their requests, and `unlisted` names none, so both stay open. */
function hostsOf(scope: string | undefined): readonly string[] | null {
  if (scope === "all") return [];
  const hosts = scope?.startsWith("hosts:") ? [...new Set(scope.slice(6).split(","))].sort() : [];
  return hosts.length > 0 && hosts.length <= 200 && !hosts.includes("") ? hosts : null;
}
/** A pattern can stand for the project's own names or for everybody's. */
function corsOf(rules: readonly string[] | null): Item<"storage">["cors"] {
  const kinds = (rules ?? ["unread"]).map((rule) => rule.split(/[: ]/, 1)[0]);
  if (kinds.includes("any")) return "any";
  return kinds.length === 0 ? "none" : kinds.every((kind) => kind === "listed") ? "listed" : null;
}

const THEIRS: Partial<Record<Kind, ResourceKind>> = {
  account: "account", zone: "zone", worker: "worker", worker_route: "route", pages_project: "pages_project", d1: "d1_database", r2: "r2_bucket", kv: "kv_namespace", queue: "queue",
  dns_record: "dns_record", ruleset: "security_policy", access_app: "security_policy", access_policy: "security_policy",
}; // prettier-ignore

type Item<S extends Section> = Items[S];
type Include = Item<"access">["policies"][number]["include"][number];
/** Everybody has to meet each `require` rule. So a policy reaches no further than any one of these, whatever it includes. */
const NARROW: readonly Include[] = ["email", "group", "domain", "ip", "token"];
const WIDE: readonly Include[] = ["everyone", "any_token"];
function reach(include: readonly Include[], selectors: readonly string[]): Include[] {
  const limit = selectors.filter((s) => s.startsWith("require:")).map((s) => pick(s.slice(8), SELECTORS)).find((s) => s !== null && NARROW.includes(s));
  return [...new Set(limit ? include.map((i) => (WIDE.includes(i) ? limit : i)) : include)];
}
const words = (node: ResourceNode, name: string): readonly string[] | null => (Array.isArray(node.attrs[name]) ? (node.attrs[name] as readonly string[]) : null);
const word = (node: ResourceNode, name: string): string | null => (typeof node.attrs[name] === "string" ? (node.attrs[name] as string) : null);
const flag = (node: ResourceNode, name: string): boolean | null => (typeof node.attrs[name] === "boolean" ? (node.attrs[name] as boolean) : null);
const pick = <T extends string>(value: string | null | undefined, table: Readonly<Record<string, T>>): T | null => (value != null && Object.hasOwn(table, value) ? table[value]! : null);

const RECORDS = new Set(["A", "AAAA", "CNAME", "TXT", "MX", "NS", "SRV", "CAA"]);
const MODES = { off: "off", flexible: "flexible", full: "full", strict: "strict", origin_pull: "strict" } as const;
const VERSIONS = { "1.0": "1.0", "1.1": "1.1", "1.2": "1.2", "1.3": "1.3" } as const;
const SWITCH: Readonly<Record<string, boolean>> = { on: true, off: false };
const PHASES = { http_request_firewall_custom: "custom", http_ratelimit: "ratelimit", http_request_firewall_managed: "managed" } as const;
const ACTIONS = { block: "block", challenge: "challenge", js_challenge: "challenge", managed_challenge: "challenge", log: "log", skip: "skip", execute: "execute" } as const;
const DECISIONS = { allow: "allow", deny: "deny", bypass: "bypass", non_identity: "service_auth" } as const;
/** Selectors whose reach is clear from their name. Any other one could mean one person or everybody. */
const SELECTORS = {
  everyone: "everyone", any_valid_service_token: "any_token", email: "email", email_list: "group", group: "group", azureAD: "group", gsuite: "group", okta: "group", saml: "group", "github-organization": "group",
  email_domain: "domain", ip: "ip", ip_list: "ip", service_token: "token", linked_app_token: "token",
} as const;
const BINDINGS = { d1: "d1", r2_bucket: "r2", kv_namespace: "kv", queue: "queue", service: "service", secret_text: "secret_text", plain_text: "plain_text", json: "plain_text" } as const;
const REGIONS = { eu: "eu", us: "us", fedramp: "fedramp", "fedramp-high": "fedramp", default: "none" } as const;

/** Conflicting observations of one setting keep that setting unknown, regardless of record order. */
function tlsSettings(rows: readonly string[] | null): ReadonlyMap<string, string | null> {
  const values = new Map<string, string | null>();
  for (const row of rows ?? []) {
    const [name, value, ...extra] = row.split("=");
    if (!name) continue;
    const previously = values.get(name);
    values.set(name, value === undefined || extra.length > 0 || (previously !== undefined && previously !== value) ? null : value);
  }
  return values;
}

/** Whole hours of a duration such as `24h` or `1h30m`, rounded up. Null when it is written in another way. */
export function hoursOf(duration: string | null): number | null {
  const m = duration === null ? null : /^(?:(\d{1,5})h)?(?:(\d{1,6})m)?(?:(\d{1,7})s)?$/.exec(duration);
  if (!m || !m[0]) return null;
  const hours = Math.ceil(Number(m[1] ?? 0) + Number(m[2] ?? 0) / 60 + Number(m[3] ?? 0) / 3600);
  return hours <= 8760 ? hours : null;
}

export function fromInventory(profile: Profile, references: References, names: InventoryNames, raw: unknown, rules: InventoryRules): Converted {
  let inventory: Inventory;
  try {
    inventory = rules.verifySnapshot(raw);
  } catch {
    throw new Denied("integrity_failed");
  }
  // Files say what was meant, not what is there.
  if (inventory.plane !== "observed" || inventory.integration === "repository") throw new Denied("observation_missing");
  const scope = inventory.accounts.find((a) => a.alias === names.account);
  if (inventory.project !== profile.project || !scope || scope.env !== profile.environment) throw new Denied("profile_conflict");
  const zones = new Map(Object.entries(names.zones));
  const env = (zone: string | null): string => (zone === null ? scope.env! : (scope.zoneEnvs[scope.zones.indexOf(zone)] ?? ""));
  if (zones.size !== profile.zones.length || new Set(zones.values()).size !== zones.size ||
      !profile.zones.every((z) => env(zones.get(z.alias) ?? "") === profile.environment)) throw new Denied("profile_conflict");

  // Both sides derive their references from the provider's ID, and neither shows it. Only here do they meet.
  const theirs = (kind: Kind, id: string, zone: string | null): string | null => {
    const theirKind = THEIRS[kind];
    return theirKind ? rules.refFor({ project: profile.project, env: env(zone), account: names.account, zone, kind: theirKind, identity: "provider", id }) : null;
  };
  const ours = new Map<Ref, string>();
  for (const target of references.all(profile)) {
    const zone = target.type === "resource" ? target.resource.zone : target.kind === "zone" ? target.alias : null;
    const id = target.type === "resource" ? target.resource.id : target.kind === "zone" ? profile.zones.find((z) => z.alias === target.alias)!.id : profile.account.id;
    const ref = theirs(target.kind, id, zone === null ? null : zones.get(zone)!);
    if (ref) ours.set(ref, target.ref);
  }
  const accountRef = references.all(profile).find((t) => t.type === "scope" && t.kind === "account")!.ref;
  const zoneRef = new Map(profile.zones.map((z) => [zones.get(z.alias)!, references.all(profile).find((t) => t.type === "scope" && t.kind === "zone" && t.alias === z.alias)!.ref]));

  const mine = inventory.nodes.filter((n) => n.account === names.account && n.identity === "provider" && (n.zone === null || zoneRef.has(n.zone)));
  if (mine.some((n) => (n.kind === "account" && ours.get(n.ref) !== accountRef) ||
      (n.kind === "zone" && (n.zone === null || ours.get(n.ref) !== zoneRef.get(n.zone))))) {
    throw new Denied("profile_conflict");
  }
  const byRef = new Map(mine.map((n) => [n.ref, n]));
  const out = new Map<Ref, { kind: string; to: ResourceNode; precedence: number | null }[]>();
  const into = new Map<Ref, ResourceNode[]>();
  for (const e of inventory.edges) {
    const [from, to] = [byRef.get(e.from), byRef.get(e.to)];
    if (!from || !to) continue;
    out.set(e.from, [...(out.get(e.from) ?? []), { kind: e.kind, to, precedence: typeof e.attrs["precedence"] === "number" ? e.attrs["precedence"] : null }]);
    if (e.kind === "protected_by") into.set(e.to, [...(into.get(e.to) ?? []), from]);
  }
  /** Records whose target is a name in a granted zone that was read in full, and is not there. */
  const lost = new Set(inventory.unresolved.filter((u) => (u.edge as string) === "points_to" && u.status === "missing").map((u) => u.from));
  const policies = (type: string): ResourceNode[] => mine.filter((n) => n.kind === "security_policy" && n.attrs["policy_type"] === type);

  const omitted: Omission[] = [];
  const items = Object.fromEntries(SECTIONS.map((s) => [s, []])) as unknown as { [K in Section]: Item<K>[] };
  /** Null: this one cannot be shown, and the section says so. */
  function put<S extends Section, T>(section: S, from: readonly T[], make: (one: T) => readonly Item<S>[] | Omission["why"], also: (one: T) => boolean = () => false): void {
    const counts = new Map<Omission["why"], number>();
    for (const one of from) {
      const made = make(one);
      if (typeof made === "string") counts.set(made, (counts.get(made) ?? 0) + 1);
      else {
        items[section].push(...made);
        if (also(one)) counts.set("not_representable", (counts.get("not_representable") ?? 0) + 1); // A part of it cannot be shown.
      }
    }
    for (const [why, count] of counts) omitted.push({ section, why, count });
  }

  // A name in a granted zone counts, also when the profile does not list its record. It is then reported for the zone.
  put("dns", mine.filter((n) => n.kind === "dns_record"), (n) => {
    const type = word(n, "type");
    if (!type || !RECORDS.has(type)) return "not_representable";
    const content = word(n, "content_digest");
    // A stand-in address, for a name that a Worker answers, is no origin. Two records with the same one share nothing.
    const place = word(n, "content_class") === "placeholder_address" ? `${n.ref}\0${content}` : content;
    const target = lost.has(n.ref) ? "missing" : (out.get(n.ref) ?? []).some((e) => e.kind === "points_to") ? "owned" : "unknown";
    const item = { ref: ours.get(n.ref) ?? zoneRef.get(n.zone!)!, name: n.label.toLowerCase(), type, proxied: flag(n, "proxied"), target, origin: content === null ? null : `org_${sha256(`posture-origin\0${place}`).slice(0, 40)}` } as Item<"dns">;
    return fits("dns", item) ? [item] : "not_representable";
  });
  put("tls", mine.filter((n) => n.kind === "zone"), (n) => {
    const set = tlsSettings(words(n, "tls_settings"));
    const https = set.get("always_use_https");
    return [{ ref: zoneRef.get(n.zone!)!, mode: pick(set.get("ssl"), MODES), min_version: pick(set.get("min_tls_version"), VERSIONS), always_https: https != null && Object.hasOwn(SWITCH, https) ? SWITCH[https]! : null, hsts: strict(words(n, "hsts")), certificate_days: null, dns_only_enforced: null }];
  });
  // Only the entry point of a phase acts by itself. Rulesets that it executes are seen through that rule.
  put("waf", policies("ruleset").filter((n) => ["root", "zone"].includes(word(n, "ruleset_kind") ?? "")), (n) => {
    const phase = pick(word(n, "phase"), PHASES);
    if (word(n, "phase") === "unknown" || word(n, "phase") === null) return "not_representable";
    if (phase === null) return []; // A phase that the rules do not ask about.
    const actions = words(n, "actions");
    if (!actions) return "not_read";
    // One entry for each rule, once Session C's reader records them. Without them, or when the numbers differ, all are unknown.
    const read = words(n, "effects");
    const effects = read?.length === actions.length ? read : [];
    const scopes = words(n, "scopes");
    const made = actions.map((text, i): Item<"waf"> | null => {
      const effect = effects[i];
      const enabled = !text.endsWith(" (disabled)");
      const action = pick(text.replace(/ \(disabled\)$/, ""), ACTIONS);
      const phases = action === "skip" ? skips(effect) : [];
      return action && { ref: ours.get(n.ref) ?? (n.zone === null ? accountRef : zoneRef.get(n.zone)!), level: n.zone === null ? "account" : "zone", phase, order: i + 1, action, enabled, log_only: action !== "execute" ? false : effect !== undefined && Object.hasOwn(LOGS, effect) ? LOGS[effect]! : null, skips: phases ?? ["managed", "ratelimit", "remaining"], hosts: phases !== null && scopes?.length === actions.length ? hostsOf(scopes[i]) : null };
    });
    return made.every((r) => r !== null) ? made : "not_representable";
  });
  put("access", policies("access_app"), (app) => {
    const hosts = (into.get(app.ref) ?? []).filter((n) => n.kind === "domain").map((n) => n.label.toLowerCase());
    const attached = (out.get(app.ref) ?? []).filter((e) => e.kind === "executes");
    if (hosts.length === 0 || attached.length !== app.attrs["policies"]) return "not_representable";
    const list = attached.map(({ to, precedence }) => {
      const [decision, selectors] = [pick(word(to, "decision"), DECISIONS), words(to, "selectors")];
      const include = (selectors ?? []).filter((s) => s.startsWith("include:")).map((s) => pick(s.slice(8), SELECTORS));
      if (!decision || precedence === null || include.length === 0 || include.includes(null)) return null;
      // A required method is known by its kind only. It may be a second factor, and it may be a password.
      const factor = selectors!.some((s) => ["require:auth_method", "require:auth_context", "require:external_evaluation"].includes(s)) ? null : false;
      return { order: precedence, decision, include: reach(include as Include[], selectors!), require_mfa: factor };
    });
    if (list.includes(null) || new Set(list.map((p) => p?.order)).size !== list.length) return "not_representable";
    // The duration of a policy comes before that of its application. The longest one that lets somebody in counts.
    const own = attached.filter(({ to }) => ["allow", "non_identity"].includes(word(to, "decision")!)).map(({ to }) => word(to, "session_duration") ?? word(app, "session_duration"));
    const sessions = (own.length > 0 ? own : [word(app, "session_duration")]).map(hoursOf);
    const session_hours = sessions.includes(null) ? null : Math.max(...(sessions as number[]));
    const made = hosts.map((host) => ({ ref: ours.get(app.ref) ?? accountRef, host, session_hours, policies: list }) as Item<"access">);
    return made.every((i) => fits("access", i)) ? made : "not_representable";
  }, (app) => inventory.gaps.some((g) => g.subject === app.ref && g.code === "link_missing" && g.kind === "domain")); // It also guards a path or a pattern.
  put("api_shield", policies("api_operation"), (n) => {
    const [method, endpoint] = [word(n, "method"), word(n, "endpoint")];
    if (!method || method === "other" || !endpoint || endpoint.includes("{masked}")) return "not_representable";
    const item: Item<"api_shield"> = { ref: zoneRef.get(n.zone!)!, operation: `${method} ${endpoint.replace(/\{([a-z0-9_]+)\}/gi, ":$1")}`, state: "full", schema_action: null, auth_action: null };
    return fits("api_shield", item) ? [item] : "not_representable";
  });
  put("workers", mine.filter((n) => n.kind === "worker"), (n) => {
    const ref = ours.get(n.ref);
    if (!ref) return "not_in_profile";
    const bindings = (out.get(n.ref) ?? []).filter((e) => e.kind === "has_binding").map(({ to: b }) => {
      const target = (out.get(b.ref) ?? []).find((e) => e.kind === "targets")?.to;
      const ref = (target && ours.get(target.ref)) ?? null;
      // The profile says what belongs to the project. A target that was seen and is not in it is somebody else's. Without
      // a known target nobody can say whose it is: `ref: null` keeps that open, and is no proof of a foreign one.
      return { name: b.label, type: pick(word(b, "type"), BINDINGS) ?? ("other" as const), ref, owned: target === undefined || ref !== null };
    });
    const item: Item<"workers"> = { ref, workers_dev: flag(n, "workers_dev"), preview_urls: flag(n, "preview_urls"), bindings };
    return fits("workers", item) ? [item] : "not_representable";
  });
  const stores = { r2_bucket: "r2", d1_database: "d1", kv_namespace: "kv" } as const;
  put("storage", mine.filter((n) => Object.hasOwn(stores, n.kind)), (n) => {
    const ref = ours.get(n.ref);
    if (!ref) return "not_in_profile";
    const domains = mine.filter((d) => d.kind === "domain" && flag(d, "enabled") === true && (out.get(d.ref) ?? []).some((e) => e.kind === "hosts" && e.to.ref === n.ref)).map((d) => d.label.toLowerCase());
    // The count also holds names of zones that nobody granted. Only when it fits are these all.
    const custom_domains = n.attrs["public_domains"] === domains.length && domains.length <= 50 ? domains.sort() : null;
    return [{ ref, kind: stores[n.kind as keyof typeof stores], dev_url: flag(n, "public_address"), custom_domains, jurisdiction: pick(word(n, "jurisdiction"), REGIONS), location_hint: word(n, "location"), cors: corsOf(words(n, "cors")) }];
  }, (n) => Number(n.attrs["public_domains"] ?? 0) > 0 && items.storage.at(-1)!.custom_domains === null);

  const zoneNames = [...zoneRef.keys()];
  const open = (kind: ResourceKind, operations?: readonly string[]) =>
    (operations ?? [undefined]).flatMap((operation) => rules.shortfalls(inventory, kind, names.account, operation === undefined ? {} : { operation })).filter((s) => s.zone === null || zoneNames.includes(s.zone));
  /** `complete` needs every read of the section, and nothing left out. */
  const coverage = (section: Section, missing: ReturnType<typeof open>): Coverage => {
    const states = new Set<string>(missing.map((s) => s.state));
    const seen = items[section].length > 0 || states.has("partial") || states.has("default_jurisdiction_only");
    if (states.size === 0) return omitted.some((o) => o.section === section) ? "partial" : "complete";
    if (seen) return "partial";
    return states.has("denied") ? "denied" : states.has("unsupported") ? "unentitled" : "absent";
  };
  const read: Record<Section, Coverage> = {
    dns: coverage("dns", open("dns_record")),
    tls: coverage("tls", open("zone")),
    waf: coverage("waf", open("security_policy", ["rulesets.account_list", "rulesets.zone_list"])),
    access: coverage("access", open("security_policy", ["access.apps", "access.policies"])),
    api_shield: least(coverage("api_shield", open("security_policy", ["api_shield.operations"])), "partial"),
    workers: coverage("workers", [...open("worker"), ...open("binding")]),
    storage: coverage("storage", [...open("r2_bucket"), ...open("d1_database"), ...open("kv_namespace")]),
    tokens: "absent", environments: "absent", dependencies: "absent",
  }; // prettier-ignore
  const at = new Date(Math.min(Date.parse(inventory.createdAt), ...inventory.cells.map((c) => Date.parse(c.observedAt)))); // The oldest look decides how old it is.
  const taken_at = Number.isFinite(at.getTime()) ? `${at.toISOString().slice(0, 19)}Z` : "";
  try {
    const snapshot = SNAPSHOT({
      contract: "gefi.cloudflare.posture-snapshot.v2", project: profile.project, environment: profile.environment, profile_digest: digest(profile), taken_at,
      sections: Object.fromEntries(SECTIONS.map((s) => [s, { coverage: read[s], items: ["complete", "partial"].includes(read[s]) ? items[s] : [] }])),
    }); // prettier-ignore
    return { snapshot, source: { digest: inventory.digest, integration: inventory.integration, omitted: omitted.sort((a, b) => (`${a.section} ${a.why}` < `${b.section} ${b.why}` ? -1 : 1)) } };
  } catch (error) {
    throw new Denied(codeOf(error) === "internal" ? "document_malformed" : codeOf(error));
  }
}
const least = (a: Coverage, b: Coverage): Coverage => (a === "complete" ? b : a);

/** Whether one item is in the closed shape of its section, tried in an otherwise empty snapshot. */
function fits<S extends Section>(section: S, item: Item<S>): boolean {
  try {
    SNAPSHOT({ contract: "gefi.cloudflare.posture-snapshot.v2", project: "x", environment: "dev", profile_digest: "0".repeat(64), taken_at: "2026-01-01T00:00:00Z", sections: Object.fromEntries(SECTIONS.map((s) => [s, { coverage: "partial", items: s === section ? [item] : [] }])) });
    return true;
  } catch {
    return false;
  }
}

/** Convert and assess in one step. The result names its source, and whether that source was a simulation. */
export function assessInventory(profile: Profile, references: References, names: InventoryNames, raw: unknown, rules: InventoryRules, expected: unknown, now: number): { readonly assessment: Assessment } & Converted {
  const converted = fromInventory(profile, references, names, raw, rules);
  return { ...converted, assessment: assess(profile, references, converted.snapshot, expected, now) };
}
