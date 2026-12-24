/** Holds an intended snapshot against an observed one. Both stay as they are; the answer refers to each side. */
import { canonicalJson, compareText } from "../canonical.ts";
import { shortfalls } from "../coverage.ts";
import { InventoryError } from "../errors.ts";
import { ResourceGraph } from "../graph.ts";
import type { Snapshot } from "../snapshot.ts";
import type { AttrValue, Ref, ResourceKind, ResourceNode } from "../types.ts";

export interface CompareOptions {
  /** Account alias in the files to the alias in the scan. Files cannot prove this, so the host states it. */
  readonly accounts: Readonly<Record<string, string>>;
  /** Environments that should exist in those accounts. Others, such as local defaults, are left out. */
  readonly environments: readonly string[];
}

/**
 * - `matches` / `differs`: seen, and the comparable settings agree or not.
 * - `absent`: a complete enumeration does not contain it.
 * - `unknown`: the enumeration was incomplete or not done.
 * - `not_comparable`: the file does not say which resource it means.
 */
export type IntentStatus = "matches" | "differs" | "absent" | "unknown" | "not_comparable";

export interface IntentRow {
  readonly intended: Ref;
  readonly observed: Ref | null;
  readonly kind: ResourceKind;
  readonly label: string;
  readonly status: IntentStatus;
  readonly fields: readonly { readonly field: string; readonly intended: AttrValue; readonly observed: AttrValue }[];
}

export interface IntentComparison {
  readonly rows: readonly IntentRow[];
  /** Seen in the account and declared by no file. A model catalogue entry is not something a file would declare. */
  readonly undeclared: readonly { readonly ref: Ref; readonly kind: ResourceKind; readonly label: string }[];
  readonly conclusive: boolean;
}

const COMPARED = ["worker", "pages_project", "d1_database", "r2_bucket", "queue", "workflow", "ai_service", "route", "domain"] as const;
const FIELDS: Partial<Record<ResourceKind, readonly string[]>> = {
  worker: ["compatibility_date", "compatibility_flags"],
  pages_project: ["build_output"],
  d1_database: ["jurisdiction"],
  r2_bucket: ["jurisdiction"],
};

export function compareIntent(intended: Snapshot, observed: Snapshot, options: CompareOptions): IntentComparison {
  if (intended.plane !== "intended" || observed.plane !== "observed") throw new InventoryError("invalid", "comparison needs one intended and one observed snapshot");
  if (intended.project !== observed.project) throw new InventoryError("conflict", "snapshots belong to different projects");
  const files = new ResourceGraph(intended);
  const cloud = new ResourceGraph(observed);
  const wanted = new Set(options.environments);
  const compared = new Set<ResourceKind>(COMPARED);
  const byName = new Map<string, ResourceNode[]>();
  for (const node of observed.nodes) {
    // Owning a name at the registrar serves nothing, so it does not fulfil a declared custom domain.
    if (node.attrs["source"] === "registrar") continue;
    const key = nameKey(node.account, node);
    const nodes = byName.get(key);
    if (nodes === undefined) byName.set(key, [node]);
    else nodes.push(node);
  }

  const rows: IntentRow[] = [];
  const claimed = new Set<Ref>();
  for (const node of intended.nodes) {
    const account = Object.hasOwn(options.accounts, node.account) ? options.accounts[node.account] : undefined;
    if (!compared.has(node.kind) || account === undefined || !(wanted.has(node.env) || usedIn(files, node, wanted))) continue;
    const found = byName.get(nameKey(account, node)) ?? [];
    for (const item of found) claimed.add(item.ref);
    const row = { intended: node.ref, observed: found.length === 1 ? (found[0] as ResourceNode).ref : null, kind: node.kind, label: node.label };
    if (found.length > 1) rows.push({ ...row, status: "not_comparable", fields: [] });
    else if (found.length === 0) rows.push({ ...row, status: enumerated(observed, node.kind, account) ? "absent" : "unknown", fields: [] });
    else {
      const other = found[0] as ResourceNode;
      const fields = differences(files, node, cloud, other);
      const unread = node.kind === "worker" && !childrenRead(observed, other.ref);
      rows.push({ ...row, status: fields.length > 0 ? "differs" : unread ? "unknown" : "matches", fields });
    }
  }
  const accounts = new Set(Object.values(options.accounts));
  const undeclared = observed.nodes
    .filter((node) => compared.has(node.kind) && accounts.has(node.account) && !claimed.has(node.ref) && node.attrs["service"] !== "workers_ai_model" && node.attrs["source"] !== "registrar")
    .map(({ ref, kind, label }) => ({ ref, kind, label }));
  const order = (a: { kind: string; label: string }, b: { kind: string; label: string }): number => compareText(a.kind, b.kind) || compareText(a.label, b.label);
  return { rows: rows.sort(order), undeclared: undeclared.sort(order), conclusive: rows.every((row) => row.status === "matches" || row.status === "differs" || row.status === "absent") };
}

/** An index, a model and a gateway are one kind here, but share no names. */
function nameKey(account: string, node: ResourceNode): string {
  return `${account}|${node.kind}|${node.kind === "ai_service" ? String(node.attrs["service"]) : ""}|${node.label}`;
}

/** A shared resource counts when a wanted environment binds or consumes it. */
function usedIn(graph: ResourceGraph, node: ResourceNode, wanted: ReadonlySet<string>): boolean {
  return node.env === "shared" && graph.neighbours(node.ref, "out", "configured_by").some((config) => wanted.has(String(config.attrs["environment"])));
}

function enumerated(snapshot: Snapshot, kind: ResourceKind, account: string): boolean {
  // A filtered enumeration cannot prove absence: the resource may exist outside the grant.
  return shortfalls(snapshot, kind, account).length === 0 && snapshot.cells.every((cell) => cell.kind !== kind || cell.account !== account || cell.filter === "all");
}

function childrenRead(snapshot: Snapshot, parent: Ref): boolean {
  return snapshot.cells.some((cell) => cell.kind === "binding" && cell.parent === parent && cell.state === "complete");
}

function differences(files: ResourceGraph, node: ResourceNode, cloud: ResourceGraph, other: ResourceNode): IntentRow["fields"] {
  const fields: { field: string; intended: AttrValue; observed: AttrValue }[] = [];
  for (const field of FIELDS[node.kind] ?? []) {
    const wanted = normal(node.attrs[field]);
    // A file that says nothing leaves the choice open, so only stated values can differ.
    if (wanted === null) continue;
    const seen = normal(other.attrs[field]);
    if (canonicalJson(wanted) !== canonicalJson(seen)) fields.push({ field, intended: wanted, observed: seen });
  }
  if (node.kind === "worker" && childrenRead(cloud.snapshot as Snapshot, other.ref)) {
    const wanted = bindingNames(files, node.ref);
    const seen = bindingNames(cloud, other.ref);
    const missing = wanted.filter((name) => !seen.includes(name));
    // Secrets are set outside the files, so only other surplus bindings are drift.
    const surplus = seen.filter((name) => !wanted.includes(name) && !/^(?:secret_text|secret_key|plain_text|json|inherit):/u.test(name));
    if (missing.length > 0) fields.push({ field: "bindings_missing", intended: missing, observed: null });
    if (surplus.length > 0) fields.push({ field: "bindings_undeclared", intended: null, observed: surplus });
  }
  return fields;
}

function bindingNames(graph: ResourceGraph, worker: Ref): readonly string[] {
  return graph.neighbours(worker, "out", "has_binding").map((binding) => `${String(binding.attrs["type"])}:${binding.label}`).sort(compareText);
}

function normal(value: AttrValue | undefined): AttrValue {
  if (value === undefined) return null;
  return typeof value === "object" && value !== null ? (value.length === 0 ? null : [...value].sort(compareText)) : value;
}
