/** Internal vocabulary of the discovery session. Public envelopes belong to `contracts/v1` (#59), not to this file. */

export const RESOURCE_KINDS = [
  "account",
  "zone",
  "domain",
  "dns_record",
  "worker",
  "pages_project",
  "deployment",
  "version",
  "build",
  "route",
  "binding",
  "d1_database",
  "r2_bucket",
  "kv_namespace",
  "queue",
  "queue_consumer",
  "durable_object_namespace",
  "security_policy",
  "ai_service",
  "workflow",
  "container",
  /** A declared or reported location, such as `jurisdiction:eu`. */
  "placement",
  /** A configuration source, such as one environment of one wrangler file. */
  "config",
] as const;
export type ResourceKind = (typeof RESOURCE_KINDS)[number];

/**
 * How an edge matters to impact analysis.
 * - `forward`: `from` depends on `to`; a change to `to` can affect `from`.
 * - `containment`: `to` lives inside `from`; deleting `from` removes `to`.
 * - `none`: descriptive only.
 */
export type Dependency = "forward" | "containment" | "none";

interface EdgeRule {
  readonly dependency: Dependency;
  readonly from: readonly ResourceKind[];
  readonly to: readonly ResourceKind[];
}

const ANY = RESOURCE_KINDS;
const SCRIPTED = ["worker", "pages_project"] as const;

export const EDGE_RULES = {
  owns: { dependency: "containment", from: ["account", "zone", "queue"], to: ANY },
  has_binding: { dependency: "forward", from: SCRIPTED, to: ["binding"] },
  targets: {
    dependency: "forward",
    from: ["binding"],
    to: [
      "worker",
      "d1_database",
      "r2_bucket",
      "kv_namespace",
      "queue",
      "durable_object_namespace",
      "ai_service",
      "workflow",
      "container",
    ],
  },
  routes_to: { dependency: "forward", from: ["route"], to: ["worker"] },
  hosts: { dependency: "forward", from: ["domain"], to: [...SCRIPTED, "r2_bucket"] },
  resolved_by: { dependency: "forward", from: ["domain", "route"], to: ["dns_record"] },
  /** The target of a CNAME, where the inventory has it. A target elsewhere is only a class of content. */
  points_to: { dependency: "forward", from: ["dns_record"], to: ["dns_record", "pages_project"] },
  has_deployment: { dependency: "containment", from: SCRIPTED, to: ["deployment"] },
  has_version: { dependency: "containment", from: ["worker"], to: ["version"] },
  has_build: { dependency: "containment", from: ["worker"], to: ["build"] },
  serves_via: { dependency: "forward", from: SCRIPTED, to: ["deployment"] },
  activates: { dependency: "forward", from: ["deployment"], to: ["version"] },
  built_from: { dependency: "forward", from: ["version", "deployment"], to: ["build"] },
  consumes: { dependency: "forward", from: ["queue_consumer"], to: ["queue"] },
  handled_by: { dependency: "forward", from: ["queue_consumer"], to: ["worker"] },
  dead_letters_to: { dependency: "forward", from: ["queue_consumer"], to: ["queue"] },
  implemented_by: {
    dependency: "forward",
    from: ["durable_object_namespace", "workflow", "container"],
    to: ["worker"],
  },
  backs: { dependency: "forward", from: ["container"], to: ["durable_object_namespace"] },
  protected_by: { dependency: "forward", from: ["account", "zone", "domain", "route"], to: ["security_policy"] },
  executes: { dependency: "forward", from: ["security_policy"], to: ["security_policy"] },
  placed_in: { dependency: "none", from: ANY, to: ["placement"] },
  inherits_from: { dependency: "forward", from: ["config"], to: ["config"] },
  configured_by: { dependency: "forward", from: ANY, to: ["config"] },
} as const satisfies Record<string, EdgeRule>;
export type EdgeKind = keyof typeof EDGE_RULES;
export const EDGE_KINDS = Object.keys(EDGE_RULES) as readonly EdgeKind[];

/** `intended` comes from repository files, `observed` from provider reads. One snapshot holds one plane. */
export type Plane = "intended" | "observed";
export type Integration = "mock" | "live" | "repository";

export type AttrValue = string | number | boolean | null | readonly string[];
export type Attrs = Readonly<Record<string, AttrValue>>;

export type Ref = string;

export interface Provenance {
  readonly source: "provider" | "repository" | "derived";
  /** Provider operation id, or the name of the deterministic rule that derived the record. */
  readonly operation: string;
  readonly path?: string;
  readonly line?: number;
  readonly commit?: string;
  readonly observedAt: string;
}

export interface ResourceNode {
  readonly ref: Ref;
  readonly kind: ResourceKind;
  readonly label: string;
  readonly env: string;
  readonly account: string;
  readonly zone: string | null;
  /** `provider` ids come from Cloudflare. `declared` ids are names in a file and prove nothing about the provider. */
  readonly identity: "provider" | "declared" | "derived";
  /** Configuration. Part of the fingerprint. */
  readonly attrs: Attrs;
  /** Measurements that move without a configuration change. Not part of the fingerprint. */
  readonly facts: Attrs;
  readonly revision: string;
  /** Coverage cell whose complete enumeration would have to include this node. */
  readonly cell: string;
  readonly provenance: Provenance;
}

export interface ResourceEdge {
  readonly from: Ref;
  readonly kind: EdgeKind;
  readonly to: Ref;
  readonly attrs: Attrs;
  readonly provenance: Provenance;
}

export const GAP_CODES = [
  "denied",
  "unavailable",
  "unsupported",
  "not_entitled",
  "rate_limited",
  "timeout",
  "internal",
  "malformed",
  "listing_blocked",
  "permission_unconfirmed",
  "approval_required",
  "page_limit",
  "cursor_loop",
  "count_mismatch",
  "conflict",
  "ownership_mismatch",
  "not_found",
  "not_attempted",
  "ambiguous_name",
  "dangling_reference",
  "target_hidden",
  "unresolved_reference",
  "unknown_type",
  "link_missing",
  "ledger_missing",
] as const;
export type GapCode = (typeof GAP_CODES)[number];

/** A typed reason why something is not known. Never carries provider text, foreign names or ids. */
export interface Gap {
  readonly code: GapCode;
  readonly kind: ResourceKind;
  readonly account: string;
  readonly zone: string | null;
  readonly subject: Ref | null;
  readonly operation: string | null;
}

export type CellState = "complete" | "partial" | "failed" | "denied" | "unsupported" | "blocked";

/** What was enumerated, how, and whether absence from it means anything. */
export interface CoverageCell {
  readonly id: string;
  readonly kind: ResourceKind;
  readonly account: string;
  readonly zone: string | null;
  readonly parent: Ref | null;
  readonly operation: string;
  readonly state: CellState;
  /** Why completeness is believed. `unpaged` means the provider offers no paging key, which is weaker evidence. */
  readonly basis: "total_count" | "end_cursor" | "short_page" | "unpaged" | "targeted" | "repository" | "none";
  /** Digest of the allow-list in force. A different filter makes absence meaningless. */
  readonly filter: string;
  readonly observedAt: string;
}

/** A reference that could not become an edge, kept so the reader sees which link is missing. */
export interface UnresolvedReference {
  readonly from: Ref;
  readonly edge: EdgeKind;
  readonly targetKind: ResourceKind;
  readonly status: "missing" | "hidden" | "unknown" | "ambiguous";
}
