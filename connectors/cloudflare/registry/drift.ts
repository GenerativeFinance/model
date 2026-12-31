/** Compare two snapshots. Any change to what a call needs or returns blocks that operation until it is reviewed. */
import { indexOperations, SNAPSHOT_CONTRACT } from "./spec.ts";
import type { OperationSnapshot, Snapshot } from "./spec.ts";

export const DRIFT_KINDS = [
  "operation_removed", "route_changed", "deprecated", "permission_removed", "permission_added", "required_argument_added", "argument_removed",
  "argument_changed", "content_type_changed", "request_changed", "response_changed", "paging_changed", "envelope_changed", "availability_changed", "not_reviewed",
] as const;
export type DriftKind = (typeof DRIFT_KINDS)[number];
export interface Drift {
  readonly id: string;
  readonly kind: DriftKind;
  readonly detail: string;
  /** Blocks the operation. Only an extra accepted permission or a new optional argument does not. */
  readonly blocks: boolean;
}

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

function compare(before: OperationSnapshot, after: OperationSnapshot): Drift[] {
  const found: Drift[] = [];
  const add = (kind: DriftKind, detail: string, blocks = true) => found.push({ id: before.id, kind, detail, blocks });
  if (before.method !== after.method || before.path !== after.path) add("route_changed", `${after.method} ${after.path}`);
  if (after.deprecated && !before.deprecated) add("deprecated", "marked as deprecated");
  const gone = before.permissions.filter((name) => !after.permissions.includes(name));
  const extra = after.permissions.filter((name) => !before.permissions.includes(name));
  if (gone.length) add("permission_removed", gone.join(", "));
  if (extra.length) add("permission_added", extra.join(", "), false);
  const old = new Map(before.query.map((parameter) => [parameter.name, parameter]));
  const now = new Map(after.query.map((parameter) => [parameter.name, parameter]));
  for (const [name, parameter] of now) {
    const earlier = old.get(name);
    if (parameter.required && !earlier?.required) add("required_argument_added", name);
    else if (earlier && !same(earlier, parameter)) add("argument_changed", name);
  }
  for (const name of old.keys()) if (!now.has(name)) add("argument_removed", name);
  if (before.pathDigest !== after.pathDigest) add("argument_changed", "path");
  const headers = after.requiredHeaders.filter((name) => !before.requiredHeaders.includes(name));
  if (headers.length) add("required_argument_added", `header ${headers.join(", ")}`);
  const removedHeaders = before.requiredHeaders.filter((name) => !after.requiredHeaders.includes(name));
  if (removedHeaders.length) add("argument_removed", `header ${removedHeaders.join(", ")}`);
  if (!same(before.requestTypes, after.requestTypes) || !same(before.responseTypes, after.responseTypes)) {
    add("content_type_changed", [...after.requestTypes, ...after.responseTypes].join(", "));
  }
  if (before.requestDigest !== after.requestDigest) add("request_changed", "request schema differs");
  if (before.responseDigest !== after.responseDigest) add("response_changed", "response schema differs");
  if (!same(before.resultInfo, after.resultInfo)) add("paging_changed", after.resultInfo.join(", "));
  if (before.envelope !== after.envelope) add("envelope_changed", after.envelope);
  // A newer endpoint exists. The old one still works, so this asks for a review and does not block.
  if (before.availability !== after.availability) add("availability_changed", String(after.availability), false);
  return found;
}

export function findDrift(before: Snapshot, after: Snapshot): Drift[] {
  if (before.contract !== SNAPSHOT_CONTRACT || after.contract !== SNAPSHOT_CONTRACT) throw new Error("unsupported operation snapshot version");
  const now = indexOperations(after.operations);
  const old = indexOperations(before.operations);
  return [
    ...before.operations.flatMap((operation): Drift[] => {
      const next = now.get(operation.id);
      return next
        ? compare(operation, next)
        : [{ id: operation.id, kind: "operation_removed", detail: `${operation.method} ${operation.path}`, blocks: true }];
    }),
    ...after.operations
      .filter((operation) => !old.has(operation.id))
      .map(({ id }): Drift => ({ id, kind: "not_reviewed", detail: "not in the reviewed snapshot", blocks: true })),
  ];
}

export const quarantined = (drift: readonly Drift[]): ReadonlySet<string> =>
  new Set(drift.filter((item) => item.blocks).map((item) => item.id));
