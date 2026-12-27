/**
 * The input of Session B's posture check (`posture/model.ts`), as far as a scan can give it.
 *
 * What the scan does not read is `null`, and a section with anything missing is `partial` or worse. The rules treat both
 * as not assessed. An item is left out, never guessed, when a required field is unknown. `left_out` counts these.
 * References are the caller's own handles, so an item without one is left out as well.
 */
import type { Items, Section, Snapshot as Posture } from "../posture/model.ts";
import { compareText, sha256 } from "./canonical.ts";
import { shortfalls } from "./coverage.ts";
import { InventoryError } from "./errors.ts";
import type { ResourceGraph } from "./graph.ts";
import { isConflict, identityReport, type HandleBinding } from "./identities.ts";
import type { Scope } from "./scope.ts";
import type { Attrs, ResourceKind, ResourceNode } from "./types.ts";

type Coverage = Posture["sections"][Section]["coverage"];
/** Kinds behind each section. A section without one is not read by discovery at all. */
const READS: Readonly<Record<Section, readonly (readonly [ResourceKind, string?])[]>> = {
  dns: [["dns_record"]], tls: [["zone"]], waf: [["security_policy", "rulesets.zone_list"], ["security_policy", "rulesets.account_list"]],
  access: [["security_policy", "access.apps"], ["security_policy", "access.policies"]], api_shield: [["security_policy", "api_shield.operations"]],
  workers: [["worker"], ["binding"]], storage: [["d1_database"], ["r2_bucket"], ["kv_namespace"]], tokens: [], environments: [], dependencies: [],
};
/** Sections in which discovery never sees everything that the model asks for. The reason goes into the report. */
export const ALWAYS_PARTIAL: Readonly<Partial<Record<Section, string>>> = {
  tls: "certificates and the switch for DNS-only records are not read",
  waf: "rule expressions and overrides are kept as digests only",
  api_shield: "the list does not say in which state an operation is",
  workers: "public addresses of Workers are not read",
  storage: "public access and CORS of buckets are not read",
};

export interface PostureInput {
  readonly graph: ResourceGraph;
  readonly scope: Scope;
  readonly environment: Posture["environment"];
  /** Digest of the policy profile that the handles belong to. */
  readonly profileDigest: string;
  readonly bindings: readonly HandleBinding[];
}
export interface PostureResult {
  readonly snapshot: Posture;
  readonly left_out: Readonly<Partial<Record<Section, number>>>;
  readonly limits: Readonly<Partial<Record<Section, string>>>;
}

const DNS_TYPES = ["A", "AAAA", "CNAME", "TXT", "MX", "NS", "SRV", "CAA"] as const;
const HOST = /^(?:\*\.)?(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$/u;
const NAME = /^[A-Za-z0-9_@./:*#-][A-Za-z0-9_@./:*# -]{0,127}$/u;
const MOST = 5000;
const oneOf = <const T extends string>(value: unknown, options: readonly T[]): T | null => (options as readonly unknown[]).includes(value) ? (value as T) : null;
const flag = (value: unknown): boolean | null => (typeof value === "boolean" ? value : null);
const words = (value: Attrs[string] | undefined): readonly string[] => (Array.isArray(value) ? value : []);

const SKIP: Readonly<Record<string, Items["waf"]["skips"][number]>> = { http_ratelimit: "ratelimit", http_request_firewall_managed: "managed", current: "remaining" };
/** A skip that is unknown, or that names a phase the rules cannot express, is taken to leave out everything. */
function skipped(effect: string): Items["waf"]["skips"][number][] {
  const all = effect.startsWith("skips:") ? effect.slice(6).split(",").map((name) => SKIP[name]) : [undefined];
  return all.includes(undefined) ? ["managed", "ratelimit", "remaining"] : (all as Items["waf"]["skips"][number][]);
}
const PHASE: Readonly<Record<string, Items["waf"]["phase"]>> = { http_request_firewall_custom: "custom", http_ratelimit: "ratelimit", http_request_firewall_managed: "managed" };
const ACTION: Readonly<Record<string, Items["waf"]["action"]>> = { block: "block", challenge: "challenge", js_challenge: "challenge", managed_challenge: "challenge", log: "log", skip: "skip", execute: "execute" };
type Include = Items["access"]["policies"][number]["include"][number];
const INCLUDE: Readonly<Record<string, Include>> = {
  everyone: "everyone", any_valid_service_token: "any_token", service_token: "token", email: "email", email_domain: "domain", email_list: "group", group: "group", azureAD: "group",
  "github-organization": "group", gsuite: "group", okta: "group", saml: "group", ip: "ip", ip_list: "ip",
};
const DECISION = { allow: "allow", deny: "deny", bypass: "bypass", non_identity: "service_auth" } as const;
const BINDING: Readonly<Record<string, Items["workers"]["bindings"][number]["type"]>> = { d1: "d1", r2_bucket: "r2", kv_namespace: "kv", queue: "queue", service: "service", secret_text: "secret_text", plain_text: "plain_text" };
const STORE = { d1_database: "d1", r2_bucket: "r2", kv_namespace: "kv" } as const;

export function postureInput({ graph, scope, environment, profileDigest, bindings }: PostureInput): PostureResult {
  const { snapshot } = graph;
  if (snapshot.plane !== "observed") throw new InventoryError("invalid", "files say what is intended, not what is there");
  const report = identityReport(graph, scope, bindings.filter((item) => item.env === environment));
  const unsafe = new Set(report.problems.filter(isConflict).flatMap((problem) => problem.handles));
  if (unsafe.size > 0) throw new InventoryError("conflict", "a handle does not name one resource in one environment");
  const handles = new Map(report.rows.flatMap((row) => (row.inventoryRef === null ? [] : [[row.inventoryRef, row.handle] as const])));

  const leftOut: Partial<Record<Section, number>> = {};
  /** Each node gives one item, several, or null when a required field is not known. */
  const collect = <S extends Section>(section: S, nodes: Iterable<ResourceNode>, item: (node: ResourceNode, ref: string) => Items[S] | readonly Items[S][] | null): Items[S][] => {
    const items: Items[S][] = [];
    for (const node of nodes) {
      const ref = handles.get(node.ref);
      const made = ref === undefined ? null : item(node, ref);
      const all = made === null ? [] : Array.isArray(made) ? (made as readonly Items[S][]) : [made as Items[S]];
      if (made === null || items.length + all.length > MOST) leftOut[section] = (leftOut[section] ?? 0) + 1;
      else items.push(...all);
    }
    return items;
  };
  const mine = [...graph.nodes()].filter((node) => node.env === environment);
  const of = (kind: ResourceKind, type?: string): readonly ResourceNode[] => mine.filter((node) => node.kind === kind && (type === undefined || node.attrs["policy_type"] === type));

  const dns = collect("dns", of("dns_record"), (node, ref) => {
    const name = node.label.toLowerCase();
    const type = oneOf(node.attrs["type"], DNS_TYPES);
    if (type === null || !HOST.test(name)) return null;
    const digest = node.attrs["content_digest"];
    // A stand-in address hides no origin, and two of them are not the same server.
    const origin = typeof digest === "string" && node.attrs["content_class"] !== "placeholder_address" ? `org_${sha256(digest).slice(0, 40)}` : null;
    // Whether the other end of a CNAME still exists would need a lookup.
    return { ref, name, type, proxied: flag(node.attrs["proxied"]), target: "unknown", origin };
  });
  const tls = collect("tls", of("zone"), (node, ref) => {
    const settings = new Map(words(node.attrs["tls_settings"]).map((item) => item.split("=", 2) as [string, string]));
    const https = settings.get("always_use_https");
    return {
      ref, mode: settings.get("ssl") === "origin_pull" ? "strict" : oneOf(settings.get("ssl"), ["off", "flexible", "full", "strict"]), min_version: oneOf(settings.get("min_tls_version"), ["1.0", "1.1", "1.2", "1.3"]),
      always_https: https === "on" ? true : https === "off" ? false : null, hsts: null, certificate_days: null, dns_only_enforced: null,
    };
  });
  const waf = collect("waf", of("security_policy", "ruleset").filter((node) => PHASE[String(node.attrs["phase"])] !== undefined && (node.attrs["ruleset_kind"] === "root" || node.attrs["ruleset_kind"] === "zone")), (node, ref) => {
    if (!Array.isArray(node.attrs["actions"])) return null;
    const effects = words(node.attrs["effects"]);
    const rules = words(node.attrs["actions"]).map((entry, index): Items["waf"] | null => {
      const [name, off] = entry.split(" ") as [string, string?];
      const action = ACTION[name];
      if (action === undefined) return null;
      const effect = effects[index] ?? "unknown";
      return { ref, level: node.zone === null ? "account" : "zone", phase: PHASE[String(node.attrs["phase"])]!, order: index + 1, action, enabled: off === undefined, log_only: action !== "execute" || effect === "acts" ? false : effect === "logs_only" ? true : null, skips: action === "skip" ? skipped(effect) : [], hosts: null };
    });
    return rules.includes(null) || rules.length > 10_000 ? null : (rules as Items["waf"][]);
  });
  const access = collect("access", of("security_policy", "access_app"), (node, ref) => {
    // Only exact host names were joined to the app. One that guards a path or a wildcard has none here.
    const hosts = [...new Set(graph.neighbours(node.ref, "in", "protected_by").filter((item) => item.kind === "domain").map((item) => item.label.toLowerCase()))].filter((host) => HOST.test(host)).sort(compareText);
    const edges = graph.edges(node.ref, "out", "executes");
    if (hosts.length === 0 || edges.length !== node.attrs["policies"] || edges.length > 50) return null;
    const policies = edges.map((edge) => policyOf(graph.node(edge.to) as ResourceNode, Number(edge.attrs["precedence"])));
    if (policies.includes(null)) return null;
    const sorted = (policies as Items["access"]["policies"][number][]).sort((a, b) => a.order - b.order);
    return hosts.map((host) => ({ ref, host, session_hours: hoursOf(node.attrs["session_duration"]), policies: sorted }));
  });
  const workers = collect("workers", of("worker"), (node, ref) => {
    const found = graph.neighbours(node.ref, "out", "has_binding").map((binding) => {
      const [target] = graph.neighbours(binding.ref, "out", "targets");
      const type = BINDING[String(binding.attrs["type"])] ?? "other";
      const open = snapshot.unresolved.find((item) => item.from === binding.ref);
      const handle = target === undefined ? null : (handles.get(target.ref) ?? null);
      // Without a target nobody can say whose resource it is. One that the grant hides belongs to somebody else.
      if ((open !== undefined && open.status !== "hidden") || !NAME.test(binding.label)) return null;
      return { name: binding.label, type, ref: handle, owned: open === undefined && (target === undefined || handle !== null) };
    });
    return found.includes(null) || found.length > 200 ? null : { ref, workers_dev: null, preview_urls: null, bindings: (found as Items["workers"]["bindings"][number][]).sort((a, b) => compareText(a.name, b.name)) };
  });
  const storage = collect("storage", mine.filter((node) => Object.hasOwn(STORE, node.kind)), (node, ref) => {
    const region = node.attrs["jurisdiction"];
    const location = node.attrs["location"];
    return {
      ref, kind: STORE[node.kind as keyof typeof STORE], dev_url: null, custom_domains: null, cors: null, location_hint: typeof location === "string" && location !== "other" ? location : null,
      jurisdiction: region === "default" ? "none" : region === "fedramp-high" ? "fedramp" : oneOf(region, ["eu", "us", "fedramp"]),
    };
  });

  const items = { dns, tls, waf, access, api_shield: [], workers, storage, tokens: [], environments: [], dependencies: [] };
  const sections = Object.fromEntries((Object.keys(items) as Section[]).map((name) => [name, { coverage: coverageOf(name), items: items[name] }])) as unknown as Posture["sections"];
  const oldest = snapshot.cells.map((cell) => cell.observedAt).sort(compareText)[0] ?? snapshot.createdAt;
  return {
    snapshot: { contract: "gefi.cloudflare.posture-snapshot.v2", project: scope.project, environment, profile_digest: profileDigest, taken_at: `${oldest.slice(0, 19)}Z`, sections },
    left_out: leftOut, limits: ALWAYS_PARTIAL,
  };

  function coverageOf(section: Section): Coverage {
    const reads = READS[section];
    // Only what is granted under this environment. A zone may differ from its account.
    const places = snapshot.accounts.flatMap((account): { account: string; zone: string | null }[] => (account.env === environment ? [{ account: account.alias, zone: null }] : account.zones.flatMap((zone, index) => (account.zoneEnvs[index] === environment ? [{ account: account.alias, zone }] : []))));
    if (reads.length === 0 || places.length === 0) return "absent";
    const open = places.flatMap(({ account, zone }) => reads.flatMap(([kind, operation]) => shortfalls(snapshot, kind, account, { zone, ...(operation === undefined ? {} : { operation }) })));
    const cells = snapshot.cells.filter((cell) => reads.some(([kind, operation]) => cell.kind === kind && (operation === undefined || cell.operation === operation)) && places.some((place) => place.account === cell.account));
    if (cells.length > 0 && cells.every((cell) => cell.state === "denied")) return "denied";
    if (cells.length > 0 && cells.every((cell) => cell.state === "unsupported")) return "unentitled";
    if (!cells.some((cell) => cell.state === "complete" || cell.state === "partial")) return "absent";
    return open.length > 0 || leftOut[section] !== undefined || ALWAYS_PARTIAL[section] !== undefined ? "partial" : "complete";
  }
}

function policyOf(node: ResourceNode, order: number): Items["access"]["policies"][number] | null {
  const decision = DECISION[node.attrs["decision"] as keyof typeof DECISION];
  const selectors = words(node.attrs["selectors"]);
  const include = selectors.filter((item) => item.startsWith("include:")).map((item) => INCLUDE[item.slice(8)]);
  if (decision === undefined || include.length === 0 || include.includes(undefined) || !(order >= 1 && order <= 1000)) return null;
  const required = selectors.filter((item) => item.startsWith("require:"));
  // The method that is required is not kept, so it may or may not be a second factor.
  return { order, decision, include: [...new Set(include as Include[])].sort(compareText), require_mfa: required.length > 0 ? null : false };
}

/** `24h`, `30m` and `1h30m`, rounded up. Null for anything else. */
function hoursOf(value: unknown): number | null {
  const match = typeof value === "string" ? /^(?:(\d{1,4})h)?(?:(\d{1,5})m)?(?:\d{1,6}s)?$/u.exec(value) : null;
  if (match === null || (match[1] === undefined && match[2] === undefined)) return null;
  const hours = Number(match[1] ?? 0) + Math.ceil(Number(match[2] ?? 0) / 60);
  return hours <= 8760 ? hours : null;
}

