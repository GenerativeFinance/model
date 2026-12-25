/** Vectorize, Workers AI, AI Gateway, Workflows and Containers (#68). Control-plane metadata only. */
import { compareText } from "../../inventory/canonical.ts";
import type { Enumeration, Place, Scan } from "../../inventory/scan.ts";
import { bool, num, oneOf, rec, str, strings } from "../../inventory/text.ts";
import type { CellState } from "../../inventory/types.ts";

export const COMPUTE_FAMILIES = ["vectorize", "workers_ai", "ai_gateway", "workflows", "containers"] as const;
export type ComputeFamily = (typeof COMPUTE_FAMILIES)[number];

/**
 * - `present`: read completely and at least one resource exists.
 * - `empty`: read completely and none exists. The product answers, which is not proof of a paid entitlement.
 * - `partial`: some records were read.
 * - `denied`, `unsupported`, `unconfirmed`: refused by policy or provider, not offered, or not cleared for use yet.
 * - `unknown`: the read failed.
 */
export type Availability = "present" | "empty" | "partial" | "denied" | "unsupported" | "unconfirmed" | "unknown";

export interface FamilyReport {
  readonly family: ComputeFamily;
  readonly account: string;
  readonly availability: Availability;
  readonly resources: number;
  /** Short findings in fixed wording, such as an unpinned image. */
  readonly notes: readonly string[];
}

export interface ComputeReadOptions {
  /** Expected region or jurisdiction by resource label. A mismatch is reported, never corrected. */
  readonly residency?: Readonly<Record<string, string>>;
  readonly report?: (report: FamilyReport) => void;
}

export function computeAdapter(options: ComputeReadOptions = {}): (scan: Scan) => Promise<void> {
  return async (scan) => {
    for (const account of scan.scope.accounts) {
      const place: Place = { account };
      const report = (family: ComputeFamily, read: Pick<Enumeration, "state" | "items">, notes: readonly string[] = []): void => {
        options.report?.({ family, account: account.alias, availability: availabilityOf(read.state, read.items.length), resources: read.items.length, notes: [...notes].sort(compareText) });
      };
      report("vectorize", ...(await readVectorize(scan, place)));
      report("workers_ai", ...(await readModels(scan, place)));
      report("ai_gateway", ...(await readGateways(scan, place)));
      report("workflows", ...(await readWorkflows(scan, place, options)));
      report("containers", ...(await readContainers(scan, place, options)));
    }
  };
}

function availabilityOf(state: CellState, count: number): Availability {
  switch (state) {
    case "complete":
      return count > 0 ? "present" : "empty";
    case "partial":
    case "denied":
    case "unsupported":
      return state;
    case "blocked":
      return "unconfirmed";
    case "failed":
      return "unknown";
  }
}

type Read = [read: Enumeration, notes?: readonly string[]];

async function readVectorize(scan: Scan, place: Place): Promise<Read> {
  const indexes = await scan.enumerate({ operation: "vectorize.list", place, idOf: (item) => str(item, "name") });
  for (const item of indexes.items) {
    const name = str(item, "name") as string;
    const config = rec(item, "config");
    scan.add(place, "vectorize.list", indexes.cell, {
      kind: "ai_service",
      id: name,
      label: name,
      attrs: {
        service: "vectorize",
        dimensions: num(config, "dimensions"),
        metric: oneOf(str(config, "metric"), ["cosine", "euclidean", "dot-product"]),
        model: str(config, "preset"),
      },
    }, item);
  }
  return [indexes];
}

/** The catalogue says a model is offered. It says nothing about use, rights or budget, so it creates no edge. */
async function readModels(scan: Scan, place: Place): Promise<Read> {
  const models = await scan.enumerate({
    operation: "ai.models",
    place,
    idOf: (item) => (str(item, "name") === null ? null : `model/${str(item, "name")}`),
  });
  for (const item of models.items) {
    const name = str(item, "name") as string;
    scan.add(place, "ai.models", models.cell, {
      kind: "ai_service",
      id: `model/${name}`,
      label: name,
      attrs: { service: "workers_ai_model", model: name, task: str(rec(item, "task"), "name"), availability: "listed" },
    }, item);
  }
  // An `ai` binding can call any model, and which one is decided in code.
  if (models.items.length > 0) scan.gap("link_missing", "ai_service", place, "ai.models");
  return [models, ["catalogue entries are offers, not deployments"]];
}

async function readGateways(scan: Scan, place: Place): Promise<Read> {
  const gateways = await scan.enumerate({
    operation: "ai_gateway.list",
    place,
    idOf: (item) => (str(item, "id") === null ? null : `gateway/${str(item, "id")}`),
  });
  for (const item of gateways.items) {
    const id = str(item, "id") as string;
    // Log settings are configuration. Prompts and responses are never requested.
    scan.add(place, "ai_gateway.list", gateways.cell, {
      kind: "ai_service",
      id: `gateway/${id}`,
      label: id,
      attrs: {
        service: "ai_gateway",
        logs_collected: bool(item, "collect_logs"),
        authentication: bool(item, "authentication"),
        cache_ttl: num(item, "cache_ttl"),
        rate_limit: num(item, "rate_limiting_limit"),
      },
    }, item);
  }
  // A Worker names its gateway in code or in a call option, which no metadata read exposes.
  if (gateways.items.length > 0) scan.gap("link_missing", "ai_service", place, "ai_gateway.list");
  return [gateways, gateways.items.length > 0 ? ["callers of a gateway are not visible in metadata"] : []];
}

async function readWorkflows(scan: Scan, place: Place, options: ComputeReadOptions): Promise<Read> {
  const notes: string[] = [];
  const workflows = await scan.enumerate({ operation: "workflows.list", place, idOf: (item) => str(item, "id") });
  for (const item of workflows.items) {
    const name = str(item, "name") ?? "unnamed";
    const instances = Object.values(rec(item, "instances")).filter((value): value is number => typeof value === "number");
    const jurisdiction = oneOf(str(item, "jurisdiction"), ["eu", "us", "fedramp"]);
    const deleted = bool(item, "script_deleted");
    const workflow = scan.add(place, "workflows.list", workflows.cell, {
      kind: "workflow",
      id: str(item, "id") as string,
      label: name,
      attrs: { class_name: str(item, "class_name"), script_deleted: deleted, jurisdiction },
      facts: { instances: instances.reduce((sum, value) => sum + value, 0) },
    }, item);
    scan.placement(workflow, place, "jurisdiction", jurisdiction, "workflows.list");
    const script = str(item, "script_name");
    if (deleted === true) notes.push(`${name}: its Worker was deleted`);
    else if (script === null) scan.gap("link_missing", "worker", place, "workflows.list", workflow);
    else scan.refer(workflow, "implemented_by", place, { kind: "worker", by: "id", value: script }, "workflows.list");
    checkResidency(options, name, jurisdiction === null ? [] : [jurisdiction], notes);
  }
  return [workflows, notes];
}

async function readContainers(scan: Scan, place: Place, options: ComputeReadOptions): Promise<Read> {
  const notes: string[] = [];
  const containers = await scan.enumerate({ operation: "containers.list", place, idOf: (item) => str(item, "id") });
  for (const item of containers.items) {
    const name = str(item, "name") ?? "unnamed";
    const configuration = rec(item, "configuration");
    const image = splitImage(str(item, "image") ?? str(configuration, "image"));
    const constraints = rec(item, "constraints");
    const regions = [...new Set([...strings(constraints, "regions"), ...strings(item, "regions")])].map((region) => region.toLowerCase()).sort(compareText);
    const jurisdiction = oneOf(str(constraints, "jurisdiction") ?? str(item, "jurisdiction"), ["eu", "us", "fedramp"]);
    const container = scan.add(place, "containers.list", containers.cell, {
      kind: "container",
      id: str(item, "id") as string,
      label: name,
      attrs: {
        image_repository: image.repository,
        image_digest: image.digest,
        instance_type: str(item, "instance_type") ?? str(configuration, "instance_type"),
        max_instances: num(item, "max_instances"),
        regions,
        jurisdiction,
        // An address of a private service is a target detail. Only its presence is recorded.
        endpoint: hasPrivateEndpoint(item) ? "private" : null,
      },
      facts: { active_instances: num(item, "instances") },
    }, item);
    for (const region of regions) scan.placement(container, place, "region", region, "containers.list");
    scan.placement(container, place, "jurisdiction", jurisdiction, "containers.list");
    if (image.digest === null) notes.push(`${name}: image is not pinned by digest`);
    if (hasPrivateEndpoint(item)) notes.push(`${name}: private endpoint withheld`);
    const namespace = str(rec(item, "durable_objects"), "namespace_id");
    if (namespace === null) scan.gap("link_missing", "durable_object_namespace", place, "containers.list", container);
    else scan.refer(container, "backs", place, { kind: "durable_object_namespace", by: "id", value: namespace }, "containers.list");
    checkResidency(options, name, [...regions, ...(jurisdiction === null ? [] : [jurisdiction])], notes);
  }
  return [containers, notes];
}

function checkResidency(options: ComputeReadOptions, name: string, actual: readonly string[], notes: string[]): void {
  const expected = options.residency === undefined || !Object.hasOwn(options.residency, name) ? undefined : options.residency[name];
  if (expected === undefined) return;
  // No reported location is not a match. It is missing evidence.
  if (actual.length === 0) notes.push(`${name}: residency is declared but not reported`);
  else if (actual.some((region) => region !== expected)) notes.push(`${name}: reported location differs from the declared residency`);
}

/** `registry/team/app:tag@sha256:…` to repository and digest. The registry host and tag stay out. */
export function splitImage(image: string | null): { readonly repository: string | null; readonly digest: string | null } {
  if (image === null) return { repository: null, digest: null };
  const [reference = "", digest] = image.split("@", 2);
  const path = reference.replace(/^[^/]+(?:\.[^/]+|:\d+)\//u, "").replace(/:[^/:]+$/u, "");
  // Images in Cloudflare's registry start with the account id, which is an identifier the caller must not see.
  const repository = path.replace(/^[0-9a-f]{32}\//u, "");
  return { repository: repository === "" ? null : repository, digest: digest !== undefined && /^sha256:[0-9a-f]{64}$/u.test(digest) ? digest : null };
}

function hasPrivateEndpoint(item: Record<string, unknown>): boolean {
  return Object.keys(rec(item, "network")).length > 0 || str(item, "endpoint") !== null;
}
