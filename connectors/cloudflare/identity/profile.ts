/**
 * Project profiles: which people and agents may do what to which Cloudflare resources, in one environment.
 *
 * A profile lists every resource by its provider ID. Nothing is owned because of its name, its zone or its account.
 * One profile covers one environment, so there is nothing to inherit from another environment.
 */
import { createHmac } from "node:crypto";
import { digest } from "../policy/canonical.ts";
import type { PrincipalKind } from "../policy/keyring.ts";
import { isZoneKind, KINDS, type Kind, OPERATIONS, ROLES } from "../policy/operations.ts";
import { Denied } from "../policy/reasons.ts";
import { bool, closed, DIGEST, ENV, type Env, int, list, NAME, names, nullable, type Of, oneOf, seconds, text, time } from "../policy/shape.ts";

const HEX32 = /^[0-9a-f]{32}$/;
const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const SCRIPT = /^[a-z0-9](?:[a-z0-9_-]{0,61}[a-z0-9])?$/;
/** The only spelling of a provider ID that is accepted. An encoded or differently cased one matches nothing. */
export const PROVIDER_ID: Readonly<Record<Kind, RegExp>> = {
  account: HEX32,
  zone: HEX32,
  worker: SCRIPT,
  worker_route: HEX32,
  pages_project: SCRIPT,
  d1: UUID,
  r2: /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/,
  kv: HEX32,
  queue: HEX32,
  dns_record: HEX32,
  zone_setting: /^[a-z0-9_]{1,64}$/,
  ruleset: HEX32,
  access_app: UUID,
  access_policy: UUID,
  api_shield: /^configuration$/,
};

const ACCOUNT_ID = text(HEX32);
const REGION = oneOf("eu", "us", "global");
const PRINCIPAL_KIND = oneOf("agent", "service", "human");
/** A label is for people. It may repeat inside and across projects and is never used to find anything. */
const LABEL = text(/^[\p{L}\p{N}][\p{L}\p{N} ._-]{0,62}$/u);
const HANDLE = text(/^vault:\/\/[a-z][a-z0-9-]{0,62}\/(?:dev|staging|prod)\/[a-z][a-z0-9-]{0,62}$/);

const PROFILE = closed({
  contract: oneOf("gefi.cloudflare.project-profile.v1"),
  project: NAME,
  environment: ENV,
  version: int(1, 1_000_000),
  phase: int(1, 5),
  not_before: time,
  expires_at: time,
  residency: REGION,
  account: closed({ alias: NAME, id: ACCOUNT_ID }),
  zones: list(closed({ alias: NAME, id: ACCOUNT_ID }), 32),
  resources: list(
    closed({
      alias: NAME,
      label: LABEL,
      kind: oneOf(...KINDS),
      id: text(/^[a-z0-9_-]{1,64}$/),
      zone: nullable(NAME),
      access: oneOf("read", "modify"),
    }),
    512,
  ),
  principals: list(
    closed({ id: NAME, kind: PRINCIPAL_KIND, operations: names(oneOf(...OPERATIONS), 32, 1), sensitive: bool }),
    64,
    1,
  ),
  reviewers: names(NAME, 16),
  operations: list(closed({ operation: oneOf(...OPERATIONS), kinds: names(oneOf(...KINDS), 32, 1) }), 32, 1),
  vault: list(closed({ role: oneOf(...ROLES), handle: HANDLE }), 4, 1),
  budget: closed({
    calls_per_day: int(1, 1_000_000),
    cost_microusd_per_day: int(0, 1_000_000_000),
    cost_microusd_per_operation: int(0, 1_000_000_000),
  }),
  retention: closed({ evidence_days: int(1, 365), audit_days: int(30, 3650) }),
});
export type Profile = Of<typeof PROFILE>;
export type Resource = Profile["resources"][number];
export type ProfilePrincipal = Profile["principals"][number];

const MAX_PROFILE_SECONDS = 90 * 86_400;
const unique = (values: readonly string[]): boolean => new Set(values).size === values.length;

export function parseProfile(value: unknown, issuer?: string): Profile {
  const p = PROFILE(value);
  const bad = (): never => {
    throw new Denied("document_malformed");
  };
  const length = seconds(p.expires_at) - seconds(p.not_before);
  if (length <= 0 || length > MAX_PROFILE_SECONDS) bad();
  if (!unique([p.account.alias, ...p.zones.map((z) => z.alias), ...p.resources.map((r) => r.alias)])) bad();
  if (!unique(p.zones.map((z) => z.id)) || !unique(p.principals.map((x) => x.id))) bad();
  if (!unique(p.vault.map((v) => v.role)) || !unique(p.vault.map((v) => v.handle))) bad();
  if (!unique(p.operations.map((o) => o.operation))) bad();
  for (const v of p.vault) if (!v.handle.startsWith(`vault://${p.project}/${p.environment}/`)) throw new Denied("credential_mismatch");
  for (const r of p.resources) {
    if (!PROVIDER_ID[r.kind].test(r.id)) throw new Denied("identifier_malformed");
    if (isZoneKind(r.kind) !== (r.zone !== null)) bad();
    const zone = p.zones.find((z) => z.alias === r.zone);
    if (r.zone !== null && !zone) bad();
    if (r.kind === "account" || (r.kind === "zone" && zone?.id !== r.id)) bad(); // An account is never owned.
  }
  if (!unique(p.resources.map((r) => resourceKey(p, r)))) bad();
  const reviewers = new Set(p.reviewers);
  // Whoever asks may not approve, and whoever grants may do neither.
  if (p.principals.some((x) => reviewers.has(x.id) || x.id === issuer) || (issuer !== undefined && reviewers.has(issuer)))
    throw new Denied("role_separation_violated");
  return p;
}

/** One identity per provider resource, the same in every project. It is a digest, so it is safe to record. */
export function resourceKey(p: Profile, r: Pick<Resource, "kind" | "id" | "zone">): string {
  const zone = r.zone === null ? null : (p.zones.find((z) => z.alias === r.zone)?.id ?? null);
  return digest({ contract: "gefi.cloudflare.resource.v1", account: p.account.id, zone, kind: r.kind, id: r.id });
}

export type Target =
  | { readonly type: "resource"; readonly kind: Kind; readonly resource: Resource; readonly key: string; readonly ref: string }
  | { readonly type: "scope"; readonly kind: "account" | "zone"; readonly alias: string; readonly key: string; readonly ref: string };

export const REF = text(/^ref_[0-9a-f]{40}$/, "resource_unknown");

/**
 * Turns resources into references and back, for one project and environment at a time.
 *
 * A reference is a keyed digest over project, environment and resource. The same resource therefore has unrelated
 * references in two projects, and a foreign reference looks exactly like an invented one.
 */
export class References {
  readonly #key: Buffer;
  constructor(key: Uint8Array) {
    if (key.length < 32) throw new Denied("signature_invalid");
    this.#key = Buffer.from(key);
  }

  #ref(p: Profile, type: string, key: string): string {
    const name = `gefi.cloudflare.ref.v1\0${p.project}\0${p.environment}\0${type}\0${key}`;
    return `ref_${createHmac("sha256", this.#key).update(name).digest("hex").slice(0, 40)}`;
  }

  all(p: Profile): Target[] {
    const scope = (kind: "account" | "zone", alias: string, id: string): Target => {
      const key = digest({ contract: "gefi.cloudflare.scope.v1", account: p.account.id, kind, id });
      return { type: "scope", kind, alias, key, ref: this.#ref(p, "scope", key) };
    };
    return [
      scope("account", p.account.alias, p.account.id),
      ...p.zones.map((z) => scope("zone", z.alias, z.id)),
      ...p.resources.map((resource): Target => {
        const key = resourceKey(p, resource);
        return { type: "resource", kind: resource.kind, resource, key, ref: this.#ref(p, "resource", key) };
      }),
    ];
  }

  resolve(p: Profile, ref: string): Target {
    const found = this.all(p).find((t) => t.ref === ref);
    if (!found) throw new Denied("resource_unknown");
    return found;
  }

  /** The reference of a provider ID, or null when this project does not own it. For links inside provider data. */
  of(p: Profile, kind: Kind, id: string, zone: string | null): string | null {
    const mine = p.resources.find((r) => r.kind === kind && r.id === id && r.zone === zone);
    return mine ? this.#ref(p, "resource", resourceKey(p, mine)) : null;
  }
}

/** Two profiles may share an account or a zone. They may not share a resource, a principal or a vault handle. */
export function assertDisjoint(a: Profile, b: Profile): void {
  if (a.project === b.project && a.environment === b.environment) return;
  const clash = (x: readonly string[], y: readonly string[]): boolean => {
    const set = new Set(x);
    return y.some((v) => set.has(v));
  };
  const keys = (p: Profile): string[] => p.resources.map((r) => resourceKey(p, r));
  if (clash(keys(a), keys(b))) throw new Denied("profile_conflict");
  if (clash(a.vault.map((v) => v.handle), b.vault.map((v) => v.handle))) throw new Denied("profile_conflict");
  if (a.project !== b.project && clash(a.principals.map((x) => x.id), b.principals.map((x) => x.id)))
    throw new Denied("profile_conflict");
}

export interface Principal {
  readonly kind: PrincipalKind;
  readonly id: string;
}
export const PRINCIPAL = closed({ kind: PRINCIPAL_KIND, id: NAME });
export { DIGEST, type Env };
