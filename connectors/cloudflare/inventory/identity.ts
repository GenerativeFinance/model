import { canonicalJson, sha256 } from "./canonical.ts";
import type { Attrs, EdgeKind, Ref, ResourceKind } from "./types.ts";

export interface IdentityParts {
  readonly project: string;
  readonly env: string;
  readonly account: string;
  readonly zone: string | null;
  readonly kind: ResourceKind;
  readonly identity: "provider" | "declared" | "derived";
  /** Provider id, or for script-scoped records the parent ref joined with the local name. */
  readonly id: string;
}

const REF = /^ref_[0-9a-f]{40}$/u;

/**
 * Opaque handle bound to project, environment, account alias, zone alias, kind and id. The same provider id in
 * another project gives another handle, and the handle does not reveal the id. Possession grants nothing.
 */
export function refFor(parts: IdentityParts): Ref {
  const { project, env, account, zone, kind, identity, id } = parts;
  return `ref_${sha256(canonicalJson(["cf-ref/1", project, env, account, zone, kind, identity, id])).slice(0, 40)}`;
}

export function isRef(value: unknown): value is Ref {
  return typeof value === "string" && REF.test(value);
}

/** Changes when configuration changes, and only then. Time, provenance and measurements are left out. */
export function fingerprint(kind: ResourceKind, label: string, attrs: Attrs): string {
  return sha256(canonicalJson(["cf-node/1", kind, label, attrs]));
}

export function edgeKey(edge: { readonly from: Ref; readonly kind: EdgeKind; readonly to: Ref }): string {
  return `${edge.from}|${edge.kind}|${edge.to}`;
}
