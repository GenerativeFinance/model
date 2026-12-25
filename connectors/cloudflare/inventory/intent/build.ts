/** Turns declarations into an intended-plane snapshot. It says what files ask for, never what Cloudflare runs. */
import { GraphBuilder } from "../builder.ts";
import { compareText, digestOf } from "../canonical.ts";
import { sealSnapshot, type Snapshot } from "../snapshot.ts";
import type { Attrs, CoverageCell, Gap, Provenance, Ref, ResourceKind } from "../types.ts";
import { isPlaceholder, type Declaration, type DeclaredTarget, type Evidence } from "./declaration.ts";
import type { DeployWorkflow } from "./workflow.ts";

/** A hostname documentation assigns to a project, such as a Pages custom domain that no wrangler key can hold. */
export interface DocumentedDomain {
  readonly hostname: string;
  readonly target: string;
  readonly targetKind: "worker" | "pages_project";
  readonly account: string;
  readonly at: Evidence;
}

export interface IntentInput {
  readonly project: string;
  readonly commit: string;
  readonly createdAt: string;
  readonly declarations: readonly Declaration[];
  readonly workflows: readonly DeployWorkflow[];
  /** Deploy target of a workflow step to the file it deploys, resolved from package manifests by the caller. */
  readonly deployTargets: ReadonlyMap<string, string>;
  readonly domains?: readonly DocumentedDomain[];
  /** Variable that declares the region of a Worker, if the project has one. */
  readonly regionVariable?: string;
  /** Files named by the profile that were missing or unreadable. */
  readonly unreadable?: readonly { readonly path: string; readonly account: string }[];
}

const SHARED = "shared";

export function buildIntent(input: IntentInput): Snapshot {
  const builder = new GraphBuilder(input.project);
  const proof = (at: Evidence, rule = "wrangler"): Provenance => ({ source: "repository", operation: rule, path: at.path, line: at.line, commit: input.commit, observedAt: input.createdAt });
  const envs = environmentsByResource(input);
  const accounts = [...new Set([...input.declarations.map((item) => item.source.account), ...(input.domains ?? []).map((item) => item.account), ...(input.unreadable ?? []).map((item) => item.account)])].sort(compareText);
  const cell = (account: string, path: string): string => `config|${account}|-|-|${path}`;

  const declare = (kind: ResourceKind, account: string, path: string, id: string, label: string, attrs: Attrs, at: Evidence, names: readonly string[] = [], zone: string | null = null): Ref => {
    const existing = builder.find(account, kind, id);
    if (existing !== undefined) {
      const known = builder.node(existing)?.attrs ?? {};
      const extra = Object.fromEntries(Object.entries(attrs).filter(([name, value]) => value !== null && known[name] === undefined));
      if (Object.keys(extra).length > 0) builder.extend(existing, { attrs: extra });
      return existing;
    }
    const used = envs.get(resourceKey(account, kind, id)) ?? new Set<string>();
    return builder.addNode({
      kind, account, id, label, attrs, names, zone,
      env: used.size === 1 ? ([...used][0] as string) : SHARED,
      identityEnv: "declared",
      identity: "declared",
      cell: cell(account, path),
      provenance: proof(at),
    });
  };
  const place = (owner: Ref, account: string, path: string, type: string, value: string | null, at: Evidence): void => {
    if (value !== null) builder.addEdge(owner, "placed_in", declare("placement", account, path, `${type}:${value}`, `${type}:${value}`, { type, value }, at), proof(at));
  };

  // Configuration files first, then units, then links, so every reference can find its target.
  const configs = new Map<Declaration, Ref>();
  for (const item of input.declarations) {
    const { source, environment, at } = item;
    configs.set(item, declare("config", source.account, source.path, `${source.path}#${environment ?? "default"}`, `${source.path}#${environment ?? "default"}`, {
      path: source.path, environment: environment ?? "default", format: item.format, role: source.role, digest: item.digest, provisioning_state: item.provisioning,
    }, at));
  }
  const units = new Map<Declaration, Ref>();
  for (const item of input.declarations) {
    const { source, at } = item;
    const region = input.regionVariable === undefined ? undefined : item.vars.get(input.regionVariable)?.value;
    const unit = declare(item.kind, source.account, source.path, item.name, item.name, {
      ...item.attrs,
      role: source.role,
      ...(item.kind === "worker" ? { main: item.main, crons: item.crons.length === 0 ? null : item.crons, region_claim: region ?? null } : {}),
    }, at);
    units.set(item, unit);
    const config = configs.get(item) as Ref;
    builder.addEdge(unit, "configured_by", config, proof(at));
    const parent = input.declarations.find((other) => other.source.path === source.path && other.environment === null);
    if (parent !== undefined && parent !== item) builder.addEdge(config, "inherits_from", configs.get(parent) as Ref, proof(at, "environment_inheritance"));
    place(unit, source.account, source.path, "region", item.placement, at);
  }

  for (const item of input.declarations) {
    const { source } = item;
    const { account, path } = source;
    const unit = units.get(item) as Ref;
    const config = configs.get(item) as Ref;
    const target = (wanted: DeclaredTarget, at: Evidence): Ref => {
      const attrs: Attrs = { ...wanted.attrs, ...(wanted.placeholder === undefined ? {} : { placeholder: wanted.placeholder }) };
      const ref = declare(wanted.kind, account, path, wanted.id, wanted.label, attrs, at);
      builder.addEdge(ref, "configured_by", config, proof(at));
      const jurisdiction = wanted.attrs?.["jurisdiction"];
      place(ref, account, path, "jurisdiction", typeof jurisdiction === "string" ? jurisdiction : null, at);
      return ref;
    };
    for (const binding of item.bindings) {
      const ref = declare("binding", account, path, `${path}#${item.environment ?? "default"}/${binding.type}/${binding.name}`, binding.name, {
        ...binding.attrs, type: binding.type, name: binding.name, environment: item.environment ?? "default", declared_target: binding.target?.label ?? null,
      }, binding.at);
      builder.addEdge(unit, "has_binding", ref, proof(binding.at));
      builder.addEdge(ref, "configured_by", config, proof(binding.at));
      if (binding.target === undefined) continue;
      if (binding.type === "service") {
        // The other Worker is declared by its own file. Declaring it here would hide that nobody does.
        // Wrangler asks for `<worker>-<environment>` as the name. A separate environment leaves open which Worker is meant.
        const uncertain = typeof binding.attrs?.["service_environment"] === "string";
        builder.refer({ from: ref, edge: "targets", target: { kind: "worker", account, by: "id", value: binding.target.id }, provenance: proof(binding.at), uncertain });
      } else if (binding.type === "durable_object_namespace") {
        const namespace = target(binding.target, binding.at);
        builder.addEdge(ref, "targets", namespace, proof(binding.at));
        const script = binding.target.id.split("/")[0] as string;
        builder.refer({ from: namespace, edge: "implemented_by", target: { kind: "worker", account, by: "id", value: script }, provenance: proof(binding.at) });
      } else {
        builder.addEdge(ref, "targets", target(binding.target, binding.at), proof(binding.at));
      }
    }
    for (const consumer of item.consumers) {
      const queue = target({ kind: "queue", id: consumer.queue, label: consumer.queue }, consumer.at);
      const ref = declare("queue_consumer", account, path, `${item.name}/${consumer.queue}`, `${item.name} consumes ${consumer.queue}`, { ...consumer.attrs, dead_letter: consumer.deadLetter !== null }, consumer.at);
      builder.addEdge(ref, "consumes", queue, proof(consumer.at));
      if (consumer.attrs["type"] === "worker") builder.addEdge(ref, "handled_by", unit, proof(consumer.at));
      builder.addEdge(ref, "configured_by", config, proof(consumer.at));
      if (consumer.deadLetter !== null) builder.addEdge(ref, "dead_letters_to", target({ kind: "queue", id: consumer.deadLetter, label: consumer.deadLetter }, consumer.at), proof(consumer.at));
    }
    for (const route of item.routes) {
      const zone = route.zone === null || isPlaceholder(route.zone) ? null : declare("zone", account, path, route.zone, route.zone, {}, route.at);
      const kind = route.customDomain ? "domain" : "route";
      const ref = route.customDomain
        ? declare("domain", account, path, route.pattern, route.pattern, { hostname: route.pattern, source: "wrangler" }, route.at)
        : declare("route", account, path, `${item.name}|${route.pattern}`, route.pattern, { pattern: route.pattern, zone_name: route.zone }, route.at);
      builder.addEdge(ref, kind === "domain" ? "hosts" : "routes_to", unit, proof(route.at, route.inherited ? "inherited_route" : "wrangler"));
      builder.addEdge(ref, "configured_by", config, proof(route.at));
      if (zone !== null) builder.addEdge(zone, "owns", ref, proof(route.at));
    }
  }

  for (const workflow of input.workflows) {
    for (const step of workflow.steps) {
      const path = step.target === null ? undefined : input.deployTargets.get(step.target);
      for (const environment of step.environments) {
        const item = input.declarations.find((other) => other.source.path === path && other.environment === environment);
        if (item === undefined) continue;
        const config = declare("config", item.source.account, workflow.path, workflow.path, workflow.path, { path: workflow.path, role: "deployment_workflow", format: "workflow" }, step.at);
        builder.addEdge(units.get(item) as Ref, "configured_by", config, proof(step.at, "deploy_workflow"), { order: step.order });
      }
    }
  }
  for (const domain of input.domains ?? []) {
    const ref = declare("domain", domain.account, domain.at.path, domain.hostname, domain.hostname, { hostname: domain.hostname, source: "documentation" }, domain.at);
    builder.refer({ from: ref, edge: "hosts", target: { kind: domain.targetKind, account: domain.account, by: "id", value: domain.target }, provenance: proof(domain.at, "documentation") });
  }

  const missing = input.unreadable ?? [];
  const graph = builder.build(() => (missing.length === 0 ? "missing" : "unknown"));
  const files = new Map<string, CoverageCell>();
  const record = (account: string, path: string, state: CoverageCell["state"]): void => {
    const id = cell(account, path);
    files.set(id, { id, kind: "config", account, zone: null, parent: null, operation: `read ${path}`, state, basis: state === "complete" ? "repository" : "none", filter: "all", observedAt: input.createdAt });
  };
  for (const node of graph.nodes) record(node.account, node.cell.split("|").at(-1) as string, "complete");
  for (const item of input.declarations) record(item.source.account, item.source.path, "complete");
  for (const item of missing) record(item.account, item.path, "failed");
  const gaps: Gap[] = [...graph.gaps, ...missing.map((item): Gap => ({ code: "unavailable", kind: "config", account: item.account, zone: null, subject: null, operation: `read ${item.path}` }))];
  return sealSnapshot({
    project: input.project,
    plane: "intended",
    integration: "repository",
    createdAt: input.createdAt,
    scopeDigest: digestOf(["repository", input.project, accounts]),
    policyRevision: "repository",
    accounts: accounts.map((alias) => ({ alias, env: null, zones: [], zoneEnvs: [] })),
    nodes: graph.nodes,
    edges: graph.edges,
    unresolved: graph.unresolved,
    cells: [...files.values()],
    gaps,
  });
}

function resourceKey(account: string, kind: ResourceKind, id: string): string {
  return `${account}|${kind}|${id}`;
}

/** Environments that mention each resource, so one used by several is shown as shared instead of by the first reader. */
function environmentsByResource(input: IntentInput): ReadonlyMap<string, ReadonlySet<string>> {
  const found = new Map<string, Set<string>>();
  const note = (account: string, kind: ResourceKind, id: string, environment: string): void => {
    const key = resourceKey(account, kind, id);
    const known = found.get(key);
    if (known === undefined) found.set(key, new Set([environment]));
    else known.add(environment);
  };
  for (const item of input.declarations) {
    const environment = item.environment ?? "default";
    const { account, path } = item.source;
    note(account, item.kind, item.name, environment);
    note(account, "config", `${path}#${environment}`, environment);
    for (const binding of item.bindings) {
      note(account, "binding", `${path}#${environment}/${binding.type}/${binding.name}`, environment);
      if (binding.target !== undefined && binding.type !== "service") note(account, binding.target.kind, binding.target.id, environment);
    }
    for (const consumer of item.consumers) {
      note(account, "queue_consumer", `${item.name}/${consumer.queue}`, environment);
      note(account, "queue", consumer.queue, environment);
      if (consumer.deadLetter !== null) note(account, "queue", consumer.deadLetter, environment);
    }
    for (const route of item.routes) note(account, route.customDomain ? "domain" : "route", route.customDomain ? route.pattern : `${item.name}|${route.pattern}`, environment);
  }
  return found;
}
