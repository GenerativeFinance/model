/**
 * What a snapshot covers, for people and programs: every product, whether discovery can read it, whether it did, and
 * what is missing. A count is a total only where `complete` is true. Names and refs of resources are not in the report.
 */
import { compareText } from "./canonical.ts";
import { isBlindSpot, shortfalls } from "./coverage.ts";
import { InventoryError } from "./errors.ts";
import { OPERATIONS, operation, PROPOSED_OPERATIONS, type Gate, type OperationId } from "./operations.ts";
import type { Snapshot } from "./snapshot.ts";
import type { ResourceKind, ResourceNode } from "./types.ts";

interface Product {
  readonly kind: ResourceKind;
  /** Reads that decide whether the resources are all there. */
  readonly lists: readonly OperationId[];
  /** Reads of more detail. */
  readonly details?: readonly OperationId[];
  /** Whether that detail was read for a resource. Without it a read that nobody asked for would look like a finished one. */
  readonly detailed?: (node: ResourceNode) => boolean;
  /** Which nodes count, where several products share a kind. */
  readonly only?: (node: ResourceNode) => boolean;
  /** What no read of discovery shows. */
  readonly never?: readonly string[];
}
const typed = (name: string, ...values: readonly string[]) => (node: ResourceNode): boolean => values.includes(String(node.attrs[name]));
const has = (name: string) => (node: ResourceNode): boolean => (node.attrs[name] ?? node.facts[name] ?? null) !== null;

export const PRODUCTS: Readonly<Record<string, Product>> = {
  "Accounts": { kind: "account", lists: ["accounts.get"] },
  "Zones": { kind: "zone", lists: ["zones.get"] },
  "TLS settings": { kind: "zone", lists: ["zones.get"], details: ["zone_settings.get"], detailed: has("tls_settings"), never: ["certificates"] },
  "HSTS": { kind: "zone", lists: ["zones.get"], details: ["zone_settings.get"], detailed: has("hsts") },
  "Pages projects": { kind: "pages_project", lists: ["pages.projects"], never: ["bindings of a project"] },
  "Pages deployments": { kind: "deployment", lists: ["pages.deployments"], only: (node) => node.attrs["environment"] !== undefined },
  "Workers": { kind: "worker", lists: ["workers.list"], never: ["cron triggers", "tail consumers"] },
  "Worker public addresses": { kind: "worker", lists: ["workers.list"], details: ["workers.subdomain"], detailed: has("preview_urls") },
  "Worker versions": { kind: "version", lists: ["workers.versions"], never: ["bindings of a version"] },
  "Worker deployments": { kind: "deployment", lists: ["workers.deployments"], only: (node) => node.attrs["environment"] === undefined },
  "Worker builds": { kind: "build", lists: ["builds.list"] },
  "Worker source": { kind: "worker", lists: ["workers.list"], details: ["workers.source"], detailed: has("source_digest"), never: ["which version a download is"] },
  "Worker bindings": { kind: "binding", lists: ["workers.settings"], never: ["values of variables and secrets"] },
  "Worker routes": { kind: "route", lists: ["workers.routes"] },
  "Domains": { kind: "domain", lists: ["workers.domains", "pages.projects", "registrar.list"], never: ["custom domains of buckets, which have their own row"] },
  "D1 databases": { kind: "d1_database", lists: ["d1.list"], details: ["d1.get"] },
  "D1 schemas and migrations": { kind: "d1_database", lists: ["d1.list"], details: ["d1.schema"], detailed: has("schema_digest"), never: ["rows"] },
  "R2 buckets": { kind: "r2_bucket", lists: ["r2.list"], details: ["r2.get"], never: ["lifecycle rules"] },
  "R2 public addresses": { kind: "r2_bucket", lists: ["r2.list"], details: ["r2.managed_domain"], detailed: has("public_address") },
  "R2 custom domains": { kind: "r2_bucket", lists: ["r2.list"], details: ["r2.custom_domains"], detailed: has("public_domains") },
  "R2 CORS": { kind: "r2_bucket", lists: ["r2.list"], details: ["r2.cors"], detailed: has("cors"), never: ["the allowed sites"] },
  "R2 objects": { kind: "r2_bucket", lists: ["r2.list"], details: ["r2.objects"], detailed: has("objects_seen"), never: ["object contents"] },
  "KV namespaces": { kind: "kv_namespace", lists: ["kv.list"] },
  "KV keys": { kind: "kv_namespace", lists: ["kv.list"], details: ["kv.keys"], detailed: has("keys_seen"), never: ["values"] },
  "Queues": { kind: "queue", lists: ["queues.list"], details: ["queues.get"], never: ["messages"] },
  "Queue consumers": { kind: "queue_consumer", lists: ["queues.consumers"] },
  "Durable Object namespaces": { kind: "durable_object_namespace", lists: ["durable_objects.list"], never: ["single objects and their storage"] },
  "Vectorize indexes": { kind: "ai_service", lists: ["vectorize.list"], only: typed("service", "vectorize"), never: ["vectors"] },
  "Workers AI models": { kind: "ai_service", lists: ["ai.models"], only: typed("service", "workers_ai_model") },
  "AI Gateways": { kind: "ai_service", lists: ["ai_gateway.list"], only: typed("service", "ai_gateway"), never: ["prompts and logs"] },
  "Workflows": { kind: "workflow", lists: ["workflows.list"], never: ["single runs"] },
  "Containers": { kind: "container", lists: ["containers.list"] },
  "DNS records": { kind: "dns_record", lists: ["dns.list"], never: ["whether a target outside the granted zones still exists"] },
  "WAF and other rulesets": { kind: "security_policy", lists: ["rulesets.zone_list", "rulesets.account_list"], details: ["rulesets.zone_get", "rulesets.account_get"], only: typed("policy_type", "ruleset"), never: ["rule expressions, kept as a digest and a list of known hosts"] },
  "Access apps": { kind: "security_policy", lists: ["access.apps"], only: typed("policy_type", "access_app") },
  "Access policies": { kind: "security_policy", lists: ["access.policies"], only: typed("policy_type", "access_policy"), never: ["people and groups in a rule", "groups, service tokens and identity providers"] },
  "Gateway rules": { kind: "security_policy", lists: ["gateway.rules"], only: typed("policy_type", "gateway_rule") },
  "API Shield": { kind: "security_policy", lists: ["api_shield.config", "api_shield.operations"], only: typed("policy_type", "api_shield", "api_operation"), never: ["discovered operations", "schemas"] },
};

/** Products without a reviewed read operation in `registry/`. Their resources can exist and nothing here will say so. */
export const NOT_READ = [
  "AI Search", "Analytics Engine", "Email Routing", "Hyperdrive", "Images", "Load Balancing", "Logpush", "Pipelines", "Secrets Store", "SSL certificates",
  "Stream", "Tunnels", "Turnstile", "Workers for Platforms", "Workers VPC", "Zaraz",
] as const;

export type ProductState =
  /** Every read finished, and nothing is known to be left out. */
  | "complete"
  /** Something was read, but not everything. `found` can still be a total when only details are missing. */
  | "partial"
  /** Nothing was read, because the policy or the provider refused. */
  | "denied"
  /** The plan or the account does not have it, or the host has not approved the read. */
  | "not_available"
  | "failed"
  | "not_attempted";

export interface ProductRow {
  readonly product: string;
  readonly state: ProductState;
  readonly found: number;
  /** True when `found` is the number of resources that exist in the scope. */
  readonly complete: boolean;
  /** Why it is not complete, with the number of reads. */
  readonly missing: readonly { readonly operation: string; readonly state: string; readonly reads: number }[];
  /** Reads that need a decision of the host first. */
  readonly needs_approval: readonly { readonly operation: OperationId; readonly gate: Gate }[];
  readonly never_read: readonly string[];
  readonly oldest: string | null;
}
export interface CoverageReport {
  readonly contract: "cf-discovery.coverage/1";
  readonly integration: Snapshot["integration"];
  readonly snapshot: string;
  readonly created_at: string;
  readonly products: readonly ProductRow[];
  readonly not_read: readonly string[];
  readonly totals: { readonly resources: number; readonly relationships: number; readonly open_relationships: Readonly<Record<string, number>>; readonly gaps: Readonly<Record<string, number>> };
  readonly relationships: Readonly<Record<string, number>>;
}

export function coverageReport(snapshot: Snapshot): CoverageReport {
  if (snapshot.plane !== "observed") throw new InventoryError("invalid", "files say what is intended, not what was read");
  const byOperation = Map.groupBy(snapshot.cells, (cell) => cell.operation);
  const byKind = Map.groupBy(snapshot.nodes, (node) => node.kind);
  const gapsOf = Map.groupBy(snapshot.gaps.filter((gap) => gap.operation !== null), (gap) => gap.operation as string);
  const products = Object.entries(PRODUCTS).map(([product, { kind, lists, details = [], detailed, only = () => true, never = [] }]): ProductRow => {
    const open = lists.flatMap((name) => snapshot.accounts.flatMap((account) => shortfalls(snapshot, kind, account.alias, { operation: name })));
    const missing = open.map((item) => ({ operation: item.operation ?? "-", state: item.state as string }));
    // Details have no cell of their own when they are read for one resource. Their gaps say what was refused.
    for (const name of details) for (const gap of gapsOf.get(name) ?? []) missing.push({ operation: name, state: gap.code });
    const nodes = (byKind.get(kind) ?? []).filter(only);
    const undetailed = detailed === undefined ? 0 : nodes.filter((node) => !detailed(node)).length;
    for (let count = missing.length - open.length; count < undetailed; count += 1) missing.push({ operation: details[0] as string, state: "not_attempted" });
    const cells = lists.flatMap((name) => byOperation.get(name) ?? []);
    const found = nodes.length;
    const states = open.map((item) => item.state);
    const read = cells.some((cell) => cell.state === "complete" || cell.state === "partial");
    const state: ProductState = missing.length === 0 ? "complete"
      : read || states.some(isBlindSpot) ? "partial"
      : states.includes("failed") ? "failed"
      : states.includes("denied") ? "denied"
      : states.includes("unsupported") ? "not_available" : "not_attempted";
    const counted = Map.groupBy(missing, (item) => `${item.operation} ${item.state}`);
    return {
      product, state, found, complete: open.length === 0,
      missing: [...counted].sort(([a], [b]) => compareText(a, b)).map(([, items]) => ({ ...(items[0] as (typeof missing)[number]), reads: items.length })),
      needs_approval: [...lists, ...details].flatMap((name) => { const { status, gate } = operation(name); return status === "gated" && gate !== undefined ? [{ operation: name, gate }] : []; }),
      never_read: never, oldest: cells.map((cell) => cell.observedAt).sort(compareText)[0] ?? null,
    };
  });
  return {
    contract: "cf-discovery.coverage/1", integration: snapshot.integration, snapshot: snapshot.digest, created_at: snapshot.createdAt, products, not_read: NOT_READ,
    totals: { resources: snapshot.nodes.length, relationships: snapshot.edges.length, open_relationships: tally(snapshot.unresolved.map((item) => item.status)), gaps: tally(snapshot.gaps.map((gap) => gap.code)) },
    relationships: tally(snapshot.edges.map((edge) => edge.kind)),
  };
}

/** Reviewed reads that no adapter calls: the lists already hold what they would add. */
const UNUSED: readonly OperationId[] = ["dns.get", "rulesets.zone_entrypoint"];
/** Operations in use that no product row mentions. A test keeps this empty. */
export function unreported(): readonly OperationId[] {
  const shown = new Set(Object.values(PRODUCTS).flatMap(({ lists, details = [] }) => [...lists, ...details]));
  return (Object.keys({ ...OPERATIONS, ...PROPOSED_OPERATIONS }) as OperationId[]).filter((name) => operation(name).status !== "not_used" && !UNUSED.includes(name) && !shown.has(name));
}

function tally(values: readonly string[]): Readonly<Record<string, number>> {
  return Object.fromEntries([...Map.groupBy(values, (value) => value)].sort(([a], [b]) => compareText(a, b)).map(([value, items]) => [value, items.length]));
}

/** A table for a page or a pull request. */
export function coverageTable(report: CoverageReport): string {
  const rows = report.products.map((row) => `| ${row.product} | ${row.state} | ${row.complete ? row.found : `at least ${row.found}`} | ${row.missing.map((item) => `${item.operation}: ${item.state} (${item.reads})`).join("; ") || "-"} | ${row.needs_approval.map((item) => item.gate).join(", ") || "-"} |`);
  return ["| Product | State | Found | Missing | Needs approval |", "|---|---|---|---|---|", ...rows, "", `Not read at all: ${report.not_read.join(", ")}.`, ""].join("\n");
}
