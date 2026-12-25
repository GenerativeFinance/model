/** GeFi's own files, roles and conventions. Kept with the tests so that the library stays free of them. */
import { execFileSync } from "node:child_process";
import { sha256 } from "../../../inventory/canonical.ts";
import { InventoryError } from "../../../inventory/errors.ts";
import { buildIntent, type DocumentedDomain, type IntentInput } from "../../../inventory/intent/build.ts";
import { isPlaceholder, type BindingDeclaration, type ConfigSource, type ConsumerDeclaration, type Declaration, type Evidence, type RepositoryFiles } from "../../../inventory/intent/declaration.ts";
import { parseJsonc } from "../../../inventory/intent/jsonc.ts";
import { reconcile, type ReconcileFinding } from "../../../inventory/intent/reconcile.ts";
import { readDeployWorkflow, type DeployWorkflow } from "../../../inventory/intent/workflow.ts";
import { readWrangler } from "../../../inventory/intent/wrangler.ts";
import type { Snapshot } from "../../../inventory/snapshot.ts";
import { isRecord, list, rec, str } from "../../../inventory/text.ts";

/** Commit that #48 names as the product baseline. */
export const PRODUCT_COMMIT = "a81d26931d59006789e1157a0260df00c39da205";

/** The files do not say which account they are for. `product` and `intelligence` are the two the documents name. */
const product = (path: string, role: ConfigSource["role"], owner: string, sourceRoot?: string): ConfigSource => ({ path, role, account: "product", owner, ...(sourceRoot === undefined ? {} : { sourceRoot }) });
const worker = (name: string): ConfigSource => product(`infrastructure/cloudflare/workers/${name}/wrangler.jsonc`, "product", "infrastructure", `infrastructure/cloudflare/workers/${name}/src`);
const PAGES_README = "platform/infra/pages/README.md";
const WORKFLOW = ".github/workflows/deploy-cloudflare.yml";
const ISOLATION: ConfigSource = { path: "infrastructure/cloudflare/intelligence/isolation.v1.json", role: "specification", account: "intelligence", owner: "intelligence" };
export const SOURCES: readonly ConfigSource[] = [
  product("platform/wrangler.jsonc", "canonical", "platform"),
  product("platform/apps/web/wrangler.build.jsonc", "tooling", "platform"),
  product("wrangler.jsonc", "legacy", "legacy-site"),
  worker("api"), worker("auth"), worker("compliance"), worker("web"),
  product("playground/apps/api/wrangler.toml", "product", "playground", "playground/apps/api/src"),
];

/** Reads blobs of one commit, so edits in a working tree cannot change the result. */
export function repositoryAt(root: string, commit = PRODUCT_COMMIT): RepositoryFiles {
  const git = (...args: string[]): string => execFileSync("git", ["-C", root, ...args], { encoding: "utf8", maxBuffer: 64 * 1024 * 1024, stdio: ["ignore", "pipe", "ignore"] });
  if (!/^[0-9a-f]{40}$/u.test(commit)) throw new InventoryError("invalid", "commit must be a full SHA");
  const paths = git("ls-tree", "-r", "--name-only", "-z", commit).split("\0").filter((path) => path !== "");
  const known = new Set(paths);
  return { commit, paths, read: (path) => (known.has(path) ? git("cat-file", "blob", `${commit}:${path}`) : null) };
}

export interface GefiIntent {
  readonly snapshot: Snapshot;
  readonly findings: readonly ReconcileFinding[];
  readonly declarations: readonly Declaration[];
}

export function gefiIntent(files: RepositoryFiles, createdAt: string): GefiIntent {
  const declarations: Declaration[] = [];
  const unreadable: { path: string; account: string }[] = [];
  const read = (source: ConfigSource, parse: (text: string) => readonly Declaration[]): void => {
    const text = files.read(source.path);
    try {
      if (text === null) throw new InventoryError("unavailable", "file is missing");
      declarations.push(...parse(text));
    } catch {
      unreadable.push({ path: source.path, account: source.account });
    }
  };
  for (const source of SOURCES) read(source, (text) => readWrangler(source, text));
  read(ISOLATION, readIsolation);

  const workflowText = files.read(WORKFLOW);
  const workflows: DeployWorkflow[] = workflowText === null ? [] : [readDeployWorkflow(WORKFLOW, workflowText)];
  const domains = documentedDomains(files);
  const input: IntentInput = {
    project: "gefi", commit: files.commit, createdAt, declarations, workflows, deployTargets: deployTargets(files), domains, regionVariable: "WORKER_REGION", unreadable,
  };
  const findings = reconcile({
    declarations, workflows, deployTargets: input.deployTargets, domains, files, regionVariable: "WORKER_REGION",
    typeRoots: ["infrastructure/cloudflare/packages/shared-types/src"], environmentVariables: ["ENVIRONMENT", "APP_ENV"],
  });
  return { snapshot: buildIntent(input), findings, declarations };
}

/** `@gefi/worker-api` to the wrangler file beside the package manifest of that name. */
function deployTargets(files: RepositoryFiles): ReadonlyMap<string, string> {
  const targets = new Map<string, string>();
  for (const { path } of SOURCES) {
    const manifest = files.read(path.replace(/[^/]+$/u, "package.json"));
    if (manifest === null) continue;
    const value = parseJsonc(manifest).value;
    const name = isRecord(value) ? str(value, "name") : null;
    if (name !== null) targets.set(name, path);
  }
  return targets;
}

/** The Pages README is the only file that names the custom domains. No wrangler key can hold them. */
function documentedDomains(files: RepositoryFiles): readonly DocumentedDomain[] {
  const lines = (files.read(PAGES_README) ?? "").split("\n");
  const line = lines.findIndex((text) => text.includes("custom domains") && text.includes("Pages project `gefi`"));
  if (line < 0) return [];
  const at: Evidence = { path: PAGES_README, line: line + 1 };
  const hosts = new Set([...(lines[line] as string).matchAll(/`((?:[a-z0-9-]+\.)*gefi\.io)`/gu)].map((match) => match[1] as string));
  return [...hosts].map((hostname) => ({ hostname, target: "gefi", targetKind: "pages_project", account: "product", at }));
}

/** The intelligence plan is a specification of its own shape. It describes resources that do not exist yet. */
function readIsolation(text: string): readonly Declaration[] {
  const located = parseJsonc(text);
  const root = isRecord(located.value) ? located.value : {};
  const at = (path: string): Evidence => ({ path: ISOLATION.path, line: located.lines.get(path) ?? 1 });
  const zone = str(rec(root, "zone"), "name") ?? "";
  const resources = new Map(list(root, "resources").filter(isRecord).map((item, index) => [str(item, "id"), { item, index }]));
  return list(root, "workers").filter(isRecord).map((item, index): Declaration => {
    const name = str(item, "name") ?? "unnamed";
    const bindings: BindingDeclaration[] = [];
    const consumers: ConsumerDeclaration[] = [];
    for (const [position, binding] of list(item, "bindings").filter(isRecord).entries()) {
      const resource = resources.get(str(binding, "resource"))?.item;
      const label = resource === undefined ? null : str(resource, "name");
      const type = str(binding, "type");
      if (resource === undefined || label === null || type === null) throw new InventoryError("invalid", "isolation file names an unknown resource");
      const here = at(`workers.${index}.bindings.${position}`);
      const allowed = list(resource, "allowed_workers").includes(str(item, "id"));
      if (!allowed) throw new InventoryError("conflict", "isolation file binds a worker its resource does not allow");
      if (type === "queue_consumer") {
        consumers.push({ queue: label, deadLetter: null, attrs: { type: "worker" }, at: here });
        continue;
      }
      const placeholder = str(resource, "resource_id");
      const [kind, bindingType] = type === "d1" ? (["d1_database", "d1"] as const) : type === "r2" ? (["r2_bucket", "r2_bucket"] as const) : (["queue", "queue"] as const);
      bindings.push({
        type: bindingType, name: str(binding, "binding") ?? "unnamed", at: here,
        target: { kind, id: label, label, ...(placeholder !== null && isPlaceholder(placeholder) && kind === "d1_database" ? { placeholder } : {}) },
      });
    }
    return {
      source: ISOLATION, format: "specification", digest: sha256(text), environment: null, kind: "worker", name, baseName: name, main: null, attrs: { workers_dev: item["workers_dev"] === true },
      vars: new Map(), secrets: list(item, "secrets").filter((value): value is string => typeof value === "string"), bindings, consumers,
      routes: list(item, "routes").filter(isRecord).map((route, position) => ({ pattern: `${str(route, "subdomain")}.${zone}${str(route, "path") ?? ""}`, zone, customDomain: false, inherited: false, at: at(`workers.${index}.routes.${position}`) })),
      migrations: [], crons: [], placement: null, provisioning: str(root, "provisioning_state"), at: at(`workers.${index}`),
    };
  });
}
