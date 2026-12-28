/**
 * Runs one invented account through every converter that this checkout has, and says where they differ.
 *
 * Session C removes `inventory/posture.ts`, and Session F's `mcp/evidence.ts` changes to the canonical converter. Both are
 * loaded by what is there, so this runs before and after each of the two merges.
 *
 * `posture.v1.json` is the shared data. It holds no code, so Sessions C and F can run it against their own callers. A
 * string that begins with `$` is replaced by an ID of the scope, one that begins with `@` by a reference of the profile,
 * and `{domain}` by the domain of the scope. integration: mock
 */
import { existsSync, readFileSync } from "node:fs";
import { type Profile, References } from "../../../identity/profile.ts";
import { shortfalls } from "../../../inventory/coverage.ts";
import { ResourceGraph } from "../../../inventory/graph.ts";
import { fingerprint, refFor } from "../../../inventory/identity.ts";
import type { Scope } from "../../../inventory/scope.ts";
import { type Snapshot as Inventory, sealSnapshot, verifySnapshot } from "../../../inventory/snapshot.ts";
import { digest } from "../../../policy/canonical.ts";
import { codeOf } from "../../../policy/reasons.ts";
import { type Assessment, assess } from "../../../posture/assess.ts";
import { fromInventory, type InventoryNames, type Omission } from "../../../posture/from-inventory.ts";
import type { Section, Snapshot } from "../../../posture/model.ts";
import { fail, FakeCloud, fixedClock, type Json, scan } from "../../C/cloud.ts";
import { NOW, profileOf } from "../world.ts";

export type Who = "canonical" | "inventory" | "mcp";
// The names are not literals, because one of the files goes away and the other one changes its types.
const [OLD, MCP] = ["../../../inventory/posture.ts", "../../../mcp/evidence.ts"].map((f) => new URL(f, import.meta.url)) as [URL, URL];
const postureInput = existsSync(OLD) ? ((await import(OLD.href)) as any).postureInput : null;
const postureEvidence = existsSync(MCP) ? ((await import(MCP.href)) as any).postureEvidence : null;
/** What each of the other two is in this checkout: its own converter, one that uses the canonical one, or not there. */
export const STATE: Readonly<Record<"inventory" | "mcp", "own" | "canonical" | "absent">> = {
  inventory: postureInput === null ? "absent" : "own",
  mcp: postureEvidence === null ? "absent" : readFileSync(MCP, "utf8").includes("posture/from-inventory.ts") ? "canonical" : "own",
};
type Place = { readonly list: string; readonly at: "account" | "zone"; readonly parent?: string };
/** One change to the good account, its policy or the finished inventory. */
export type Edit =
  | (Place & { readonly do: "set"; readonly row: number; readonly with: Json })
  | (Place & { readonly do: "add"; readonly rows: readonly Json[] })
  | (Place & { readonly do: "replace"; readonly rows: readonly Json[] })
  | { readonly do: "setting"; readonly name: string; readonly value: unknown }
  | { readonly do: "ruleset"; readonly at: "account" | "zone"; readonly phase: string; readonly rules: readonly Json[] }
  | { readonly do: "refuse"; readonly operation: string; readonly code: "denied" | "timeout" | "not_entitled" | "unsupported" }
  | { readonly do: "expect"; readonly with: Json }
  /** Change the finished inventory, and seal it again as a later version of the reader would. */
  | { readonly do: "node"; readonly kind: string; readonly type?: string; readonly attrs: Json }
  | { readonly do: "reverse" } | { readonly do: "age"; readonly hours: number } | { readonly do: "withdraw"; readonly alias: string };
export interface Difference {
  readonly disposition: "stricter" | "unsupported" | "defect";
  /** Findings that the canonical converter gives and this one does not, and the other way round. */
  readonly lost?: readonly string[];
  readonly extra?: readonly string[];
  /** Rules that pass here although the canonical converter leaves them open. The worst kind. */
  readonly looser?: readonly string[];
  readonly why: string;
}
export interface Case {
  readonly name: string;
  readonly group: "full" | "partial" | "denied" | "revoked" | "stale";
  readonly edits: readonly Edit[];
  readonly findings: readonly string[];
  readonly omitted: readonly string[];
  /** Coverage of the sections that differ from the good account. */
  readonly coverage: Readonly<Partial<Record<Section, string>>>;
  readonly refused?: string;
  readonly differences: Readonly<Partial<Record<"inventory" | "mcp", Difference>>>;
}
export interface Fixture {
  readonly contract: "gefi.cloudflare.posture-parity.v1";
  readonly scopes: Readonly<Record<string, { readonly project: string; readonly domain: string }>>;
  readonly account: { readonly lists: readonly (Place & { readonly rows: readonly Json[] })[]; readonly settings: Readonly<Record<string, string>> };
  readonly policy: Json;
  readonly coverage: Readonly<Record<Section, string>>;
  readonly cases: readonly Case[];
}
export const FILE = new URL("./posture.v1.json", import.meta.url);
export const fixture = JSON.parse(readFileSync(FILE, "utf8")) as Fixture;

const KEY = Buffer.alloc(32, 9); // The same references in every run, so that a difference is never one of chance.
export interface World {
  readonly profile: Profile;
  readonly references: References;
  readonly scope: Scope;
  readonly fill: <T>(value: T) => T;
  readonly names: InventoryNames;
}
export function worldOf(name: string): World {
  const { project, domain } = fixture.scopes[name]!;
  const profile = profileOf(project);
  const references = new References(KEY);
  const [account, zone] = [profile.account.id, profile.zones[0]!.id];
  const swap = (text: string): string => {
    const t = text.replaceAll("{domain}", domain);
    if (t === "$account") return account;
    if (t === "$zone") return zone;
    if (t.startsWith("$")) return profile.resources.find((r) => r.alias === t.slice(1))!.id;
    if (t.startsWith("@")) return references.all(profile).find((r) => (r.type === "scope" ? r.alias : r.resource.alias) === t.slice(1))!.ref;
    return t;
  };
  const fill = <T>(value: T): T => (typeof value === "string" ? swap(value) : Array.isArray(value) ? value.map(fill) : value !== null && typeof value === "object" ? Object.fromEntries(Object.entries(value).map(([k, v]) => [k, fill(v)])) : value) as T;
  const scope: Scope = { project, profile: "reader", policyRevision: "p1", revoked: false, accounts: [{ alias: "main", id: account, env: "dev", isolation: "dedicated", zones: [{ alias: "shop", id: zone }] }], approvals: { confirmedOperations: ["registrar.list", "containers.list", "r2.get"] } };
  return { profile, references, scope, fill, names: { account: "main", zones: { "zone-a": "shop" } } };
}

export function cloudOf(w: World, edits: readonly Edit[] = []): FakeCloud {
  const cloud = new FakeCloud();
  const [account, zone] = [w.fill("$account"), w.fill("$zone")];
  const owner = (at: "account" | "zone"): string => (at === "zone" ? zone : account);
  cloud.item("accounts.get", account, { id: account, type: "standard" }).item("zones.get", zone, { id: zone, name: w.fill("{domain}"), status: "active", type: "full", account: { id: account } });
  for (const [id, value] of Object.entries(fixture.account.settings)) cloud.item("zone_settings.get", zone, { id, value }, id);
  for (const l of fixture.account.lists) cloud.list(l.list as "dns.list", owner(l.at), w.fill([...l.rows]), w.fill(l.parent ?? ""));
  const refused = new Map<string, "denied" | "timeout" | "not_entitled" | "unsupported">();
  for (const e of edits) {
    if (e.do === "set") Object.assign(cloud.rows(e.list as "dns.list", owner(e.at), w.fill(e.parent ?? ""))[e.row]!, w.fill(e.with));
    else if (e.do === "add") cloud.rows(e.list as "dns.list", owner(e.at), w.fill(e.parent ?? "")).push(...w.fill([...e.rows]));
    else if (e.do === "replace") cloud.list(e.list as "dns.list", owner(e.at), w.fill([...e.rows]), w.fill(e.parent ?? ""));
    else if (e.do === "setting") cloud.item("zone_settings.get", zone, { id: e.name, value: e.value }, e.name);
    else if (e.do === "refuse") refused.set(e.operation, e.code);
    else if (e.do === "ruleset") {
      const id = `rs-${e.phase}-${e.at}`;
      cloud.rows(e.at === "zone" ? "rulesets.zone_list" : "rulesets.account_list", owner(e.at)).push({ id, kind: e.at === "zone" ? "zone" : "root", phase: e.phase, version: "1" });
      cloud.item(e.at === "zone" ? "rulesets.zone_get" : "rulesets.account_get", owner(e.at), { id, version: "1", rules: w.fill([...e.rules]) }, id);
    }
  }
  if (refused.size > 0) cloud.fault = (r) => (refused.has(r.operation) ? fail(refused.get(r.operation)!) : undefined);
  return cloud;
}
export async function inventoryOf(w: World, edits: readonly Edit[] = []): Promise<Inventory> {
  const age = edits.reduce((n, e) => n + (e.do === "age" ? e.hours : 0), 0);
  const { snapshot } = await scan({ cloud: cloudOf(w, edits), scope: w.scope, clock: fixedClock((NOW - age * 3600) * 1000) });
  const late = edits.filter((e) => e.do === "node");
  const reverse = edits.some((e) => e.do === "reverse");
  if (late.length === 0 && !reverse) return snapshot;
  const { schema: _, digest: __, contentDigest: ___, ...draft } = structuredClone(snapshot) as any;
  for (const e of late) for (const n of draft.nodes) if (n.kind === e.kind && (e.type === undefined || n.attrs.policy_type === e.type)) {
    for (const [k, v] of Object.entries(e.attrs)) if (v === null) delete n.attrs[k]; else n.attrs[k] = v;
    n.revision = fingerprint(n.kind, n.label, n.attrs);
  }
  if (reverse) for (const list of ["nodes", "edges", "cells", "gaps", "unresolved"]) draft[list].reverse();
  return sealSnapshot(draft);
}
export function policyOf(w: World, edits: readonly Edit[] = []): Json {
  return w.fill(Object.assign({}, fixture.policy, ...edits.filter((e) => e.do === "expect").map((e) => e.with)) as Json);
}

const KINDS: Readonly<Record<string, string>> = { d1: "d1_database", r2: "r2_bucket", kv: "kv_namespace", ruleset: "zone_ruleset" };
/** The handles of a profile in the form that Sessions A, C and F use. */
export const handlesOf = (w: World, profile: Profile = w.profile) => w.references.all(profile).filter((t) => t.kind !== "ruleset").map((t) => {
  const zone = profile.zones[0]!.id;
  const resource = t.type === "resource" ? t.resource : null;
  return {
    ref: t.ref, kind: KINDS[t.kind] ?? t.kind, label: t.type === "scope" ? t.alias : t.resource.label, revision: null, profile: profile.project, env: profile.environment, parentRef: null, accountId: profile.account.id,
    zoneId: resource ? (resource.zone === null ? null : zone) : t.kind === "zone" ? zone : null, nativeId: resource ? resource.id : t.kind === "zone" ? zone : profile.account.id,
  }; // prettier-ignore
});

export interface Result {
  readonly refused: string | null;
  readonly snapshot: Snapshot | null;
  readonly assessment: Assessment | null;
  readonly omitted: readonly string[];
}
export function convert(who: Who, w: World, profile: Profile, inventory: Inventory): { readonly snapshot: Snapshot; readonly omitted: readonly string[] } {
  if (who === "canonical") {
    const { snapshot, source } = fromInventory(profile, w.references, w.names, inventory, { verifySnapshot, shortfalls, refFor });
    return { snapshot, omitted: source.omitted.map((o: Omission) => `${o.section} ${o.why} ${o.count}`) };
  }
  const common = { scope: w.scope, environment: profile.environment, profileDigest: digest(profile) };
  const counts = (of: Readonly<Partial<Record<string, number>>>): string[] => Object.entries(of).map(([s, n]) => `${s} ${n}`).sort();
  if (who === "inventory") {
    const { snapshot, left_out } = postureInput({ ...common, graph: new ResourceGraph(inventory), bindings: handlesOf(w, profile) });
    return { snapshot, omitted: counts(left_out) };
  }
  if (STATE.mcp === "canonical") {
    const { snapshot, omitted } = postureEvidence({ scan: inventory, scope: w.scope, profile, references: w.references });
    return { snapshot, omitted: omitted.map((o: Omission) => `${o.section} ${o.why} ${o.count}`) };
  }
  const { snapshot, leftOut } = postureEvidence({ ...common, scan: inventory, resources: handlesOf(w, profile), project: profile.project });
  return { snapshot, omitted: counts(leftOut) };
}
export function run(who: Who, w: World, inventory: Inventory, edits: readonly Edit[]): Result {
  const gone = new Set(edits.filter((e) => e.do === "withdraw").map((e) => e.alias));
  const profile: Profile = gone.size === 0 ? w.profile : { ...w.profile, version: w.profile.version + 1, resources: w.profile.resources.filter((r) => !gone.has(r.alias)) };
  try {
    const { snapshot, omitted } = convert(who, w, profile, inventory);
    return { refused: null, snapshot, omitted, assessment: assess(profile, w.references, snapshot, policyOf(w, edits), NOW + 60) };
  } catch (error) {
    return { refused: codeOf(error), snapshot: null, assessment: null, omitted: [] };
  }
}
/** Findings as `rule subject severity`, without the reference, so that both scopes give the same words. */
export const findings = (r: Result, domain: string): string[] => (r.assessment?.findings ?? []).map((f) => `${f.rule} ${f.subject} ${f.severity}`.replaceAll(domain, "{domain}")).sort();
export const passes = (r: Result): Set<string> => new Set((r.assessment?.judgments ?? []).filter((j) => j.state === "pass").map((j) => j.rule));

/** What one of the other converters gives differently. Null: nothing that a reader of the assessment could see. */
export function difference(canonical: Result, other: Result, domain: string): Pick<Difference, "lost" | "extra" | "looser"> | null {
  const [a, b] = [findings(canonical, domain), findings(other, domain)];
  const lost = a.filter((f) => !b.includes(f));
  const extra = b.filter((f) => !a.includes(f));
  const known = passes(canonical);
  const looser = [...passes(other)].filter((r) => !known.has(r)).sort();
  if (canonical.refused !== other.refused) lost.push(`refused ${canonical.refused ?? "nothing"} instead of ${other.refused ?? "nothing"}`);
  return lost.length + extra.length + looser.length === 0 ? null : { ...(lost.length ? { lost } : {}), ...(extra.length ? { extra } : {}), ...(looser.length ? { looser } : {}) };
}
