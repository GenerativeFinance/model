/** Workers, Pages, versions, deployments, builds, routes and custom domains (#66). Metadata only, except `source.ts`. */
import { compareText } from "../../inventory/canonical.ts";
import type { Place, Scan } from "../../inventory/scan.ts";
import { bool, isRecord, list, num, oneOf, rec, str, strings } from "../../inventory/text.ts";
import type { Attrs, Ref, ResourceKind } from "../../inventory/types.ts";
import type { RestrictedArtifacts } from "../../inventory/ports.ts";
import { compareWorkerSource, type SourceExpectation } from "./source.ts";

export { workerSourceHandler, type ReviewedBuild, type SourceHandlerOptions } from "./handler.ts";
export { compareWorkerSource, moduleSetDigest, type SourceExpectation } from "./source.ts";

export interface WorkerReadOptions {
  /** Compare the deployed bytes of these Workers with a reviewed build. Each name also needs a source approval. */
  readonly source?: { readonly expectations: Readonly<Record<string, SourceExpectation>>; readonly artifacts: RestrictedArtifacts };
}

export function workersAdapter(options: WorkerReadOptions = {}): (scan: Scan) => Promise<void> {
  return async (scan) => {
    for (const account of scan.scope.accounts) {
      const place: Place = { account };
      await readWorkers(scan, place, options);
      await readPages(scan, place);
      await readDomains(scan, place);
      for (const zone of account.zones) await readRoutes(scan, { account, zone });
    }
  };
}

const COMMIT = /^[0-9a-f]{40}$/u;
const SOURCES = ["api", "dash", "dashboard", "wrangler", "terraform", "workers_ci", "github", "gitlab"] as const;
const STAGES = ["queued", "initialize", "clone_repo", "build", "deploy"] as const;
const STATUSES = ["success", "idle", "active", "failure", "canceled", "skipped", "queued", "running", "initializing", "stopped"] as const;
const OUTCOMES = ["success", "fail", "failed", "skipped", "cancelled", "canceled", "terminated"] as const;

async function readWorkers(scan: Scan, place: Place, options: WorkerReadOptions): Promise<void> {
  const workers = await scan.enumerate({
    operation: "workers.list",
    place,
    idOf: (item) => str(item, "id"),
    // Settings are readable by name, so allow-listed Workers of a shared account are found without listing it.
    targeted: { operation: "workers.settings", param: "script_name", inject: "id" },
  });
  for (const item of workers.items) {
    const name = str(item, "id") as string;
    const worker = scan.add(place, "workers.list", workers.cell, {
      kind: "worker",
      id: name,
      label: name,
      attrs: {
        compatibility_date: str(item, "compatibility_date"),
        compatibility_flags: sorted(strings(item, "compatibility_flags")),
        handlers: sorted(strings(item, "handlers")),
        has_assets: bool(item, "has_assets"),
        logpush: bool(item, "logpush"),
        migration_tag: str(item, "migration_tag"),
        observability: bool(rec(item, "observability"), "enabled"),
        placement_mode: oneOf(str(item, "placement_mode") ?? str(rec(item, "placement"), "mode"), ["smart", "targeted", "off"]),
        usage_model: oneOf(str(item, "usage_model"), ["standard", "bundled", "unbound"]),
      },
      facts: { modified_on: str(item, "modified_on") },
    }, item);
    const region = str(rec(item, "placement"), "region");
    scan.placement(worker, place, "region", region, "workers.list");
    await readAddresses(scan, place, worker, name);
    await readBindings(scan, place, worker, name);
    const versions = await readVersions(scan, place, worker, name);
    await readBuilds(scan, place, worker, str(item, "tag"), versions);
    await readDeployments(scan, place, worker, name);
    const expected = options.source?.expectations[name];
    if (options.source !== undefined && expected !== undefined) {
      await compareWorkerSource(scan, place, { ref: worker, name }, expected, options.source.artifacts);
    }
  }
}

/** Whether a Worker answers under workers.dev, and whether each version has an address of its own. */
async function readAddresses(scan: Scan, place: Place, worker: Ref, name: string): Promise<void> {
  if (!scan.confirmed("workers.subdomain", place)) return;
  const item = await scan.single("workers.subdomain", place, { path: { script_name: name }, subject: worker });
  if (item === null) return;
  const [workers_dev, preview_urls] = [bool(item, "enabled"), bool(item, "previews_enabled")];
  // One without the other is not the published form, so neither is taken.
  if (workers_dev === null || preview_urls === null) scan.gap("malformed", "worker", place, "workers.subdomain", worker);
  else scan.builder.extend(worker, { attrs: { workers_dev, preview_urls } });
}

interface BindingTarget {
  readonly kind: ResourceKind;
  readonly by: "id" | "name";
  /** First present field wins. */
  readonly fields: readonly string[];
}

const TARGETS: Readonly<Record<string, BindingTarget>> = {
  d1: { kind: "d1_database", by: "id", fields: ["database_id", "id"] },
  kv_namespace: { kind: "kv_namespace", by: "id", fields: ["namespace_id"] },
  r2_bucket: { kind: "r2_bucket", by: "id", fields: ["bucket_name"] },
  queue: { kind: "queue", by: "name", fields: ["queue_name"] },
  durable_object_namespace: { kind: "durable_object_namespace", by: "id", fields: ["namespace_id"] },
  service: { kind: "worker", by: "id", fields: ["service"] },
  vectorize: { kind: "ai_service", by: "id", fields: ["index_name"] },
  workflow: { kind: "workflow", by: "name", fields: ["workflow_name"] },
};
/** Bindings that carry their own meaning and point at nothing this inventory models. */
const SELF_CONTAINED = new Set([
  "assets", "browser", "images", "inherit", "json", "media", "plain_text", "ratelimit", "secret_key", "secret_text", "version_metadata",
  "text_blob", "data_blob", "wasm_module", "worker_loader",
]);
/** Bindings to products outside the five families. Their target exists but is not inventoried. */
const UNMODELLED = new Set([
  "ai_search", "ai_search_namespace", "analytics_engine", "artifacts", "dispatch_namespace", "flagship", "hyperdrive", "k2", "messaging",
  "mtls_certificate", "pipelines", "secrets_store_secret", "send_email", "vpc_network", "vpc_service",
]);
const SECRET_TYPES = new Set(["secret_text", "secret_key", "secrets_store_secret"]);

async function readBindings(scan: Scan, place: Place, worker: Ref, name: string): Promise<void> {
  const bindings = await scan.enumerate({
    operation: "workers.settings",
    place,
    parent: worker,
    path: { script_name: name },
    itemsIn: "bindings",
    idOf: (item) => (str(item, "name") !== null && str(item, "type") !== null ? `${str(item, "type")}/${str(item, "name")}` : null),
  });
  for (const item of bindings.items) {
    const type = str(item, "type") as string;
    const label = str(item, "name") as string;
    const target = Object.hasOwn(TARGETS, type) ? TARGETS[type] : undefined;
    const known = target !== undefined || type === "ai" || SELF_CONTAINED.has(type) || UNMODELLED.has(type);
    // Values of plain_text and json bindings are configuration, but may hold anything. They are never copied.
    const binding = scan.add(place, "workers.settings", bindings.cell, {
      kind: "binding",
      id: `${worker}/${type}/${label}`,
      label,
      attrs: {
        name: label,
        type: known ? type : "unknown",
        class_name: type === "durable_object_namespace" || type === "workflow" ? str(item, "class_name") : null,
        entrypoint: type === "service" ? str(item, "entrypoint") : null,
        service_environment: type === "service" ? str(item, "environment") : null,
        jurisdiction: oneOf(str(item, "jurisdiction"), ["eu", "us", "fedramp", "fedramp-high"]),
        secret: SECRET_TYPES.has(type) ? true : null,
      },
    }, item);
    scan.link(worker, "has_binding", binding, "workers.settings");
    if (!known) scan.gap("unknown_type", "binding", place, "workers.settings", binding);
    else if (UNMODELLED.has(type)) scan.gap("unsupported", "binding", place, "workers.settings", binding);
    if (target === undefined) continue;
    const field = target.fields.find((candidate) => str(item, candidate) !== null);
    if (field === undefined) scan.gap("link_missing", target.kind, place, "workers.settings", binding);
    else scan.refer(binding, "targets", place, { kind: target.kind, by: target.by, value: str(item, field) as string }, "workers.settings");
  }
}

async function readVersions(scan: Scan, place: Place, worker: Ref, name: string): Promise<readonly { ref: Ref; commit: string | null }[]> {
  const versions = await scan.enumerate({
    operation: "workers.versions",
    place,
    parent: worker,
    path: { script_name: name },
    itemsIn: "items",
    idOf: (item) => str(item, "id"),
  });
  return versions.items.map((item) => {
    const metadata = rec(item, "metadata");
    const commit = commitOf(rec(item, "annotations"), "workers/commit_hash") ?? commitOf(rec(metadata, "annotations"), "workers/commit_hash");
    const number = num(item, "number");
    const id = str(item, "id") as string;
    const ref = scan.add(place, "workers.versions", versions.cell, {
      kind: "version",
      id,
      label: number === null ? "version" : `v${number}`,
      attrs: {
        number,
        commit,
        source: oneOf(str(metadata, "source"), SOURCES),
        has_preview: bool(metadata, "hasPreview") ?? bool(metadata, "has_preview"),
      },
      facts: { created_on: str(metadata, "created_on") },
    }, item);
    scan.link(worker, "has_version", ref, "workers.versions");
    return { ref, commit };
  });
}

async function readBuilds(scan: Scan, place: Place, worker: Ref, tag: string | null, versions: readonly { ref: Ref; commit: string | null }[]): Promise<void> {
  if (tag === null) {
    scan.gap("link_missing", "build", place, "builds.list", worker);
    return;
  }
  const builds = await scan.enumerate({
    operation: "builds.list",
    place,
    parent: worker,
    path: { external_script_id: tag },
    idOf: (item) => str(item, "build_uuid") ?? str(item, "id"),
  });
  const byCommit = new Map<string, Ref[]>();
  for (const item of builds.items) {
    const trigger = rec(item, "build_trigger_metadata");
    const commit = commitOf(trigger, "commit_hash");
    const outcome = oneOf(str(item, "build_outcome"), OUTCOMES);
    const ref = scan.add(place, "builds.list", builds.cell, {
      kind: "build",
      id: (str(item, "build_uuid") ?? str(item, "id")) as string,
      label: commit === null ? "build" : `build ${commit.slice(0, 12)}`,
      attrs: { commit, outcome, branch: str(trigger, "branch"), status: oneOf(str(item, "status"), STATUSES) },
      facts: { created_on: str(item, "created_on") },
    }, item);
    scan.link(worker, "has_build", ref, "builds.list");
    if (commit !== null && outcome === "success") byCommit.set(commit, [...(byCommit.get(commit) ?? []), ref]);
  }
  // A version is tied to a build only by an exact commit shared by exactly one successful build. Time is not evidence.
  for (const { ref, commit } of versions) {
    const matches = commit === null ? [] : (byCommit.get(commit) ?? []);
    if (matches.length === 1) scan.builder.addEdge(ref, "built_from", matches[0] as Ref, scan.derived("build_commit_match"));
    else scan.gap(matches.length > 1 ? "ambiguous_name" : "link_missing", "build", place, "builds.list", ref);
  }
}

async function readDeployments(scan: Scan, place: Place, worker: Ref, name: string): Promise<void> {
  const deployments = await scan.enumerate({
    operation: "workers.deployments",
    place,
    parent: worker,
    path: { script_name: name },
    itemsIn: "deployments",
    idOf: (item) => str(item, "id"),
  });
  const refs: { ref: Ref; created: string }[] = [];
  for (const item of deployments.items) {
    const raw = list(item, "versions");
    const split = raw
      .filter(isRecord)
      .map((entry) => ({ id: str(entry, "version_id"), percentage: num(entry, "percentage") }));
    const ref = scan.add(place, "workers.deployments", deployments.cell, {
      kind: "deployment",
      id: str(item, "id") as string,
      label: `${name} deployment`,
      attrs: {
        source: oneOf(str(item, "source"), SOURCES),
        strategy: oneOf(str(item, "strategy"), ["percentage"]),
        split: split.map((entry) => entry.percentage ?? 0).sort((a, b) => b - a).map(String),
      },
      facts: { created_on: str(item, "created_on") },
    }, item);
    scan.link(worker, "has_deployment", ref, "workers.deployments");
    const total = split.reduce((sum, entry) => sum + (entry.percentage ?? 0), 0);
    if (split.length === 0 || split.length !== raw.length || new Set(split.map(({ id }) => id)).size !== split.length ||
      split.some(({ id, percentage }) => id === null || percentage === null || percentage < 0 || percentage > 100) || Math.abs(total - 100) > 0.01) {
      scan.gap("malformed", "deployment", place, "workers.deployments", ref);
    } else {
      for (const { id, percentage } of split) {
        if (id === null) continue;
        scan.refer(ref, "activates", place, { kind: "version", by: "id", value: id }, "workers.deployments", { percentage });
      }
    }
    const created = str(item, "created_on");
    if (created !== null && Number.isFinite(Date.parse(created))) refs.push({ ref, created });
  }
  // The newest deployment serves traffic. That is known only when all were read and one is newest.
  refs.sort((a, b) => Date.parse(b.created) - Date.parse(a.created));
  const [newest, second] = refs;
  const unique = newest !== undefined && (second === undefined || Date.parse(newest.created) > Date.parse(second.created));
  if (deployments.state === "complete" && unique && refs.length === deployments.items.length) {
    scan.builder.addEdge(worker, "serves_via", newest.ref, scan.derived("newest_deployment"));
  } else {
    scan.gap("link_missing", "deployment", place, "workers.deployments", worker);
  }
}

async function readPages(scan: Scan, place: Place): Promise<void> {
  const projects = await scan.enumerate({
    operation: "pages.projects",
    place,
    idOf: (item) => str(item, "name"),
  });
  for (const item of projects.items) {
    const name = str(item, "name") as string;
    const build = rec(item, "build_config");
    const project = scan.add(place, "pages.projects", projects.cell, {
      kind: "pages_project",
      id: name,
      label: name,
      names: str(item, "subdomain") === null ? [] : [(str(item, "subdomain") as string).toLowerCase()],
      attrs: {
        production_branch: str(item, "production_branch"),
        build_root: str(build, "root_dir"),
        build_output: str(build, "destination_dir"),
        uses_functions: bool(item, "uses_functions"),
        subdomain: str(item, "subdomain"),
        source_type: oneOf(str(rec(item, "source"), "type"), ["github", "gitlab"]),
      },
    }, item);
    for (const hostname of strings(item, "domains")) {
      addDomain(scan, place, "pages.projects", projects.cell, `pages/${name}/${hostname}`, { hostname, source: "pages" }, project);
    }
    await readPagesDeployments(scan, place, project, name, str(rec(item, "canonical_deployment"), "id"));
  }
}

async function readPagesDeployments(scan: Scan, place: Place, project: Ref, name: string, canonical: string | null): Promise<void> {
  const deployments = await scan.enumerate({
    operation: "pages.deployments",
    place,
    parent: project,
    path: { project_name: name },
    idOf: (item) => str(item, "id"),
  });
  for (const item of deployments.items) {
    const stage = rec(item, "latest_stage");
    const metadata = rec(rec(item, "deployment_trigger"), "metadata");
    const environment = oneOf(str(item, "environment"), ["preview", "production"]);
    const ref = scan.add(place, "pages.deployments", deployments.cell, {
      kind: "deployment",
      id: str(item, "id") as string,
      label: `${name} ${environment ?? "deployment"}`,
      attrs: {
        environment,
        branch: str(metadata, "branch"),
        commit: commitOf(metadata, "commit_hash"),
        stage: oneOf(str(stage, "name"), STAGES),
        status: oneOf(str(stage, "status"), STATUSES),
        skipped: bool(item, "is_skipped"),
      },
      facts: { created_on: str(item, "created_on") },
    }, item);
    scan.link(project, "has_deployment", ref, "pages.deployments");
  }
  // Pages names the production deployment itself, so no guess from dates is needed.
  if (canonical === null) scan.gap("link_missing", "deployment", place, "pages.projects", project);
  else scan.refer(project, "serves_via", place, { kind: "deployment", by: "id", value: canonical }, "pages.projects");
}

async function readDomains(scan: Scan, place: Place): Promise<void> {
  // The zone and hostname decide whether a record is ours, so one without them leaves the whole list open.
  const domains = await scan.enumerate({
    operation: "workers.domains",
    place,
    idOf: (item) => (str(item, "hostname") !== null && str(item, "zone_id") !== null ? str(item, "id") : null),
  });
  const zones = new Map(place.account.zones.map((zone) => [zone.id, zone]));
  for (const item of domains.items) {
    const zone = zones.get(str(item, "zone_id") ?? "");
    const hostname = str(item, "hostname") as string;
    // A dedicated account can still hold a zone this project was not granted. Its domains are not even counted.
    if (zone === undefined) {
      scan.withhold();
      continue;
    }
    const service = str(item, "service");
    const ref = addDomain(scan, { ...place, zone }, "workers.domains", domains.cell, str(item, "id") as string, {
      hostname,
      source: "workers",
      enabled: bool(item, "enabled"),
    }, undefined, item);
    if (service !== null) scan.refer(ref, "hosts", place, { kind: "worker", by: "id", value: service }, "workers.domains");
    else scan.gap("link_missing", "worker", place, "workers.domains", ref);
  }
}

function addDomain(scan: Scan, place: Place, id: "pages.projects" | "workers.domains", cell: string, key: string, attrs: Attrs & { hostname: string }, host?: Ref, item?: Record<string, unknown>): Ref {
  const ref = scan.add(place, id, cell, { kind: "domain", id: key, label: attrs.hostname, attrs }, item);
  if (host !== undefined) scan.link(ref, "hosts", host, id);
  return ref;
}

async function readRoutes(scan: Scan, place: Place): Promise<void> {
  const routes = await scan.enumerate({ operation: "workers.routes", place, idOf: (item) => (str(item, "pattern") === null ? null : str(item, "id")) });
  for (const item of routes.items) {
    const pattern = str(item, "pattern") as string;
    const script = str(item, "script");
    // A route without a script is valid: it switches Workers off for the pattern. A malformed script is not that.
    const off = script === null && (item["script"] === undefined || item["script"] === null || item["script"] === "");
    const route = scan.add(place, "workers.routes", routes.cell, {
      kind: "route",
      id: str(item, "id") as string,
      label: pattern,
      attrs: { pattern, disabled: off ? true : null },
    }, item);
    if (script !== null) scan.refer(route, "routes_to", place, { kind: "worker", by: "id", value: script }, "workers.routes");
  }
}

function commitOf(source: Record<string, unknown>, field: string): string | null {
  const value = str(source, field);
  return value !== null && COMMIT.test(value) ? value : null;
}

function sorted(values: readonly string[]): readonly string[] | null {
  return values.length === 0 ? null : [...values].sort(compareText);
}
