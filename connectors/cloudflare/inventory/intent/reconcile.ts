/** Deterministic checks of declared configuration. Each finding quotes file and line and claims nothing about live state. */
import { compareText } from "../canonical.ts";
import type { DocumentedDomain } from "./build.ts";
import type { Declaration, Evidence, RepositoryFiles } from "./declaration.ts";
import type { DeployWorkflow } from "./workflow.ts";

export const RECONCILE_RULES = {
  legacy_configuration: "A configuration marked legacy is still in the repository.",
  duplicate_name: "Two different products declare a resource with the same name.",
  environment_name_conflict: "Files use different words for the same environment.",
  environment_label_differs: "The environment a Worker reports differs from the environment it is deployed under.",
  service_environment_mismatch: "A service binding names a base Worker and an environment, but that environment deploys under a suffixed name.",
  service_not_declared: "A service binding names a Worker no file declares.",
  binding_missing_in_environment: "Source reads a name that some environments declare and this one does not.",
  binding_never_declared: "Source reads a resource binding that no environment declares.",
  value_never_declared: "Source reads a variable or secret that no environment declares. Secrets set by hand leave no trace in files.",
  placeholder_identity: "A resource id is a placeholder, so the file does not say which resource is meant.",
  shared_placeholder: "Differently named resources use the same placeholder text.",
  durable_object_without_migration: "A bound Durable Object class has no migration that creates it.",
  implementation_missing: "Configuration names source that is not in the repository.",
  no_deployment_path: "No workflow deploys this environment.",
  deploys_unknown_target: "A workflow deploys something no file declares.",
  undeclared_hostname: "A variable names a hostname that no route or custom domain declares.",
  residency_not_enforced: "A Worker claims a region, but no storage binding declares a jurisdiction.",
  cross_region_dependency: "A Worker that claims one region binds to a Worker that claims another.",
  duplicate_ownership: "Files with different owners declare the same resource.",
  duplicate_route: "Two Workers declare the same route.",
  not_provisioned: "A specification describes resources that it marks as not provisioned.",
} as const;
export type RuleId = keyof typeof RECONCILE_RULES;

export interface ReconcileFinding {
  readonly rule: RuleId;
  /** `conflict`: declarations contradict each other. `gap`: something is missing. `notice`: worth knowing. */
  readonly severity: "conflict" | "gap" | "notice";
  readonly subjects: readonly string[];
  readonly evidence: readonly Evidence[];
}

export interface ReconcileInput {
  readonly declarations: readonly Declaration[];
  readonly workflows: readonly DeployWorkflow[];
  readonly deployTargets: ReadonlyMap<string, string>;
  readonly domains: readonly DocumentedDomain[];
  readonly files: RepositoryFiles;
  /** Folders whose TypeScript declares the types of environment names. */
  readonly typeRoots: readonly string[];
  readonly regionVariable?: string;
  readonly environmentVariables: readonly string[];
}

const SYNONYMS: readonly (readonly string[])[] = [["prod", "production", "live"], ["stage", "staging"], ["dev", "development"]];
const BINDING_TYPES = /^(?:Ai|Fetcher|D1Database|R2Bucket|KVNamespace|Vectorize|VectorizeIndex|Queue|DurableObjectNamespace|AnalyticsEngineDataset|Workflow|Hyperdrive|BrowserWorker|ImagesBinding|SendEmail|RateLimit)\b/u;

export function reconcile(input: ReconcileInput): readonly ReconcileFinding[] {
  const found: ReconcileFinding[] = [];
  const add = (rule: RuleId, severity: ReconcileFinding["severity"], subjects: readonly string[], evidence: readonly Evidence[]): void => {
    found.push({ rule, severity, subjects, evidence: evidence.slice(0, 20) });
  };
  const { declarations } = input;
  const label = (item: Declaration): string => `${item.source.path}#${item.environment ?? "default"}`;
  const inProduct = declarations.filter((item) => item.source.role !== "legacy" && item.source.role !== "tooling");

  for (const item of declarations) {
    if (item.source.role === "legacy") add("legacy_configuration", "notice", [label(item), item.name], [item.at]);
    if (item.provisioning === "unprovisioned") add("not_provisioned", "notice", [item.name], [item.at]);
  }
  names(declarations, add);
  environments(input, inProduct, label, add);
  services(declarations, label, add);
  placeholders(declarations, label, add);
  for (const item of inProduct) {
    durableObjects(item, label, add);
    implementation(input, item, label, add);
  }
  sourceNames(input, inProduct, add);
  deployments(input, inProduct, label, add);
  hostnames(input, inProduct, label, add);
  if (input.regionVariable !== undefined) regions(declarations, input.regionVariable, label, add);
  ownership(declarations, add);

  const text = (item: ReconcileFinding): string => [item.rule, ...item.subjects, ...item.evidence.map((at) => `${at.path}:${String(at.line).padStart(6, "0")}`)].join("\u0000");
  return found.sort((a, b) => compareText(text(a), text(b)));
}

type Add = (rule: RuleId, severity: ReconcileFinding["severity"], subjects: readonly string[], evidence: readonly Evidence[]) => void;
type Label = (item: Declaration) => string;

function groupBy<T>(items: Iterable<T>, key: (item: T) => string): ReadonlyMap<string, readonly T[]> {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const group = groups.get(key(item));
    if (group === undefined) groups.set(key(item), [item]);
    else group.push(item);
  }
  return groups;
}

function names(declarations: readonly Declaration[], add: Add): void {
  for (const [, items] of groupBy(declarations, (item) => `${item.source.account}|${item.name}`)) {
    const paths = new Set(items.map((item) => item.source.path));
    if (paths.size > 1) add("duplicate_name", "conflict", [items[0]?.name as string, ...items.map((item) => `${item.kind} in ${item.source.path}`)], items.map((item) => item.at));
  }
}

function environments(input: ReconcileInput, declarations: readonly Declaration[], label: Label, add: Add): void {
  const used = new Map<string, Evidence[]>();
  const note = (word: string, at: Evidence): void => {
    used.set(word, [...(used.get(word) ?? []), at]);
  };
  for (const item of declarations) if (item.environment !== null) note(item.environment, item.at);
  for (const workflow of input.workflows) for (const step of workflow.steps) for (const word of step.environments) if (word !== null) note(word, step.at);
  for (const words of SYNONYMS) {
    const present = words.filter((word) => used.has(word));
    if (present.length > 1) add("environment_name_conflict", "conflict", present, present.flatMap((word) => (used.get(word) ?? []).slice(0, 4)));
  }
  for (const item of declarations) {
    if (item.environment === null) continue;
    for (const name of input.environmentVariables) {
      const declared = item.vars.get(name);
      if (declared?.value == null || declared.value === item.environment) continue;
      add("environment_label_differs", "notice", [label(item), `${name}=${declared.value}`], [declared.at]);
    }
  }
}

function services(declarations: readonly Declaration[], label: Label, add: Add): void {
  for (const item of declarations) {
    for (const binding of item.bindings) {
      if (binding.type !== "service" || binding.target === undefined) continue;
      const wanted = binding.target.id;
      const environment = binding.attrs?.["service_environment"];
      const candidates = declarations.filter((other) => other.kind === "worker" && other.source.account === item.source.account);
      if (!candidates.some((other) => other.name === wanted)) add("service_not_declared", "gap", [label(item), binding.name, wanted], [binding.at]);
      if (typeof environment !== "string") continue;
      const deployed = candidates.find((other) => other.baseName === wanted && other.environment === environment);
      if (deployed === undefined) add("service_not_declared", "gap", [label(item), binding.name, `${wanted} (${environment})`], [binding.at]);
      else if (deployed.name !== wanted) add("service_environment_mismatch", "conflict", [label(item), binding.name, `binds ${wanted}`, `deploys as ${deployed.name}`], [binding.at, deployed.at]);
    }
  }
}

function placeholders(declarations: readonly Declaration[], label: Label, add: Add): void {
  const uses = declarations.flatMap((item) => item.bindings.flatMap((binding) => (binding.target?.placeholder === undefined ? [] : [{ item, binding, target: binding.target, text: binding.target.placeholder }])));
  for (const { item, binding, target } of uses) add("placeholder_identity", item.environment === null ? "notice" : "gap", [label(item), binding.name, target.label], [binding.at]);
  // Only named environments: every local default uses the same zeros on purpose.
  for (const [text, group] of groupBy(uses.filter(({ item }) => item.environment !== null), ({ item, text }) => `${item.source.account}|${text}`)) {
    const paths = new Set(group.map(({ item }) => item.source.path));
    if (paths.size > 1) add("shared_placeholder", "conflict", [text.split("|")[1] as string, ...group.map(({ item, binding }) => `${label(item)} ${binding.name}`)], group.map(({ binding }) => binding.at));
  }
}

function durableObjects(item: Declaration, label: Label, add: Add): void {
  const live = new Set<string>();
  for (const migration of item.migrations) {
    for (const { name } of migration.created) live.add(name);
    for (const name of migration.removed) live.delete(name);
  }
  for (const binding of item.bindings) {
    if (binding.type !== "durable_object_namespace" || binding.target === undefined) continue;
    const [script, className = ""] = binding.target.id.split("/");
    if (script === item.name && !live.has(className)) add("durable_object_without_migration", "gap", [label(item), className], [binding.at]);
  }
}

function implementation(input: ReconcileInput, item: Declaration, label: Label, add: Add): void {
  const { files } = input;
  const folder = item.source.path.split("/").slice(0, -1).join("/");
  const inFolder = (path: string): string => normalizePath(folder === "" ? path : `${folder}/${path}`);
  if (item.main !== null && item.provisioning === null && !files.paths.includes(inFolder(item.main))) add("implementation_missing", "gap", [label(item), item.main], [item.at]);
  if (item.source.sourceRoot === undefined) return;
  const source = sourceOf(files, [item.source.sourceRoot]);
  for (const binding of item.bindings) {
    const directory = binding.target?.attrs?.["migrations_dir"];
    if (typeof directory === "string" && !files.paths.some((path) => path.startsWith(`${inFolder(directory)}/`))) add("implementation_missing", "gap", [label(item), directory], [binding.at]);
    const className = binding.attrs?.["class_name"];
    if (binding.type === "durable_object_namespace" && typeof className === "string" && binding.target?.id.startsWith(`${item.name}/`) && !source.some(({ text }) => exportsClass(text, className))) {
      add("implementation_missing", "gap", [label(item), `class ${className}`], [binding.at]);
    }
  }
  const consumer = item.consumers.find((entry) => entry.attrs["type"] === "worker");
  if (consumer !== undefined && !source.some(({ text }) => /\bqueue\s*[(:]/u.test(text))) add("implementation_missing", "gap", [label(item), "queue handler"], [consumer.at]);
  if (item.crons.length > 0 && !source.some(({ text }) => /\bscheduled\b/u.test(text))) add("implementation_missing", "gap", [label(item), "scheduled handler"], [item.at]);
}

/** Compares `env.NAME` in source with what each environment declares. */
function sourceNames(input: ReconcileInput, declarations: readonly Declaration[], add: Add): void {
  const types = declaredTypes(input);
  for (const [path, items] of groupBy(declarations, (item) => item.source.path)) {
    const root = items[0]?.source.sourceRoot;
    if (root === undefined) continue;
    const reads = new Map<string, Evidence>();
    for (const { path: file, text } of sourceOf(input.files, [root])) {
      for (const [index, line] of text.split("\n").entries()) {
        for (const match of line.replace(/\/\/.*$/u, "").matchAll(/\benv\??\.([A-Z][A-Z0-9_]*)\b/gu)) {
          const name = match[1] as string;
          if (!reads.has(name)) reads.set(name, { path: file, line: index + 1 });
        }
      }
    }
    const declares = (item: Declaration, name: string): boolean => item.vars.has(name) || item.secrets.includes(name) || item.bindings.some((binding) => binding.name === name);
    const undeclared: { name: string; at: Evidence }[] = [];
    for (const [name, at] of [...reads].sort(([a], [b]) => compareText(a, b))) {
      const without = items.filter((item) => !declares(item, name));
      if (without.length === 0) continue;
      if (without.length < items.length) {
        const environments = without.map((item) => item.environment ?? "default");
        add("binding_missing_in_environment", "notice", [path, name, ...environments], [at, ...without.map((item) => item.at)]);
      } else if (BINDING_TYPES.test(types.get(name) ?? "")) add("binding_never_declared", "gap", [path, name, types.get(name) as string], [at, items[0]?.at as Evidence]);
      else undeclared.push({ name, at });
    }
    if (undeclared.length > 0) add("value_never_declared", "notice", [path, ...undeclared.map((item) => item.name)], undeclared.map((item) => item.at));
  }
}

function deployments(input: ReconcileInput, declarations: readonly Declaration[], label: Label, add: Add): void {
  const covered = new Set<string>();
  for (const workflow of input.workflows) {
    for (const step of workflow.steps) {
      const path = step.target === null ? undefined : input.deployTargets.get(step.target);
      for (const environment of step.environments) {
        if (declarations.some((item) => item.source.path === path && item.environment === environment)) covered.add(`${path}#${environment}`);
        else add("deploys_unknown_target", "conflict", [step.target ?? "working directory", environment ?? "default"], [step.at]);
      }
    }
    for (const at of workflow.unresolved) add("deploys_unknown_target", "gap", ["environment cannot be read from the file"], [at]);
  }
  for (const item of declarations) {
    // Pages builds from its own Git integration, and a top level with environments beside it is a local default.
    if (item.kind === "pages_project" || item.provisioning !== null || item.source.role === "local_only") continue;
    if (item.environment === null && declarations.some((other) => other.source.path === item.source.path && other.environment !== null)) continue;
    if (!covered.has(`${item.source.path}#${item.environment}`)) add("no_deployment_path", "gap", [label(item), item.name], [item.at]);
  }
}

function hostnames(input: ReconcileInput, declarations: readonly Declaration[], label: Label, add: Add): void {
  const zones = new Set(declarations.flatMap((item) => item.routes.flatMap((route) => route.zone ?? [])));
  const served = [...input.domains.map((item) => item.hostname), ...declarations.flatMap((item) => item.routes.map((route) => route.pattern.replace(/^https?:\/\//u, "").split("/")[0] as string))];
  // A route may begin with `*`, which stands for any beginning of the hostname.
  const isServed = (host: string): boolean => served.some((pattern) => (pattern.startsWith("*") ? host.endsWith(pattern.slice(1)) : host === pattern));
  const missing = new Map<string, { evidence: Evidence[]; uses: string[] }>();
  for (const item of declarations) {
    for (const [name, { value, at }] of item.vars) {
      const host = value !== null && /^https:\/\//u.test(value) && URL.canParse(value) ? new URL(value).hostname : null;
      if (host === null || isServed(host) || ![...zones].some((zone) => host === zone || host.endsWith(`.${zone}`))) continue;
      const entry = missing.get(host) ?? { evidence: [], uses: [] };
      entry.evidence.push(at);
      entry.uses.push(`${label(item)} ${name}`);
      missing.set(host, entry);
    }
  }
  for (const [host, { evidence, uses }] of missing) add("undeclared_hostname", "gap", [host, ...uses], evidence);
}

function regions(declarations: readonly Declaration[], variable: string, label: Label, add: Add): void {
  const regionOf = (item: Declaration): string | null => item.vars.get(variable)?.value ?? null;
  const known = declarations.flatMap((item) => regionOf(item) ?? []);
  if (new Set(known).size < 2) return;
  const usual = [...groupBy(known, (region) => region)].sort(([, a], [, b]) => b.length - a.length)[0]?.[0];
  for (const item of declarations) {
    const region = regionOf(item);
    if (region === null || item.environment === null) continue;
    const storage = item.bindings.filter((binding) => ["d1", "r2_bucket", "kv_namespace"].includes(binding.type));
    // Reported for the Workers whose claim sets them apart. The common region is where nothing special is promised.
    if (region !== usual && storage.length > 0 && storage.every((binding) => binding.target?.attrs?.["jurisdiction"] == null) && item.placement === null) {
      add("residency_not_enforced", "gap", [label(item), region, ...storage.map((binding) => binding.target?.label ?? binding.name)], [item.vars.get(variable)?.at as Evidence, ...storage.map((binding) => binding.at)]);
    }
    for (const binding of item.bindings) {
      if (binding.type !== "service" || binding.target === undefined) continue;
      const environment = binding.attrs?.["service_environment"];
      const target = declarations.find((other) => (typeof environment === "string" ? other.baseName === binding.target?.id && other.environment === environment : other.name === binding.target?.id));
      const other = target === undefined ? null : regionOf(target);
      if (target !== undefined && other !== null && other !== region) add("cross_region_dependency", "notice", [label(item), region, binding.name, target.name, other], [binding.at, target.vars.get(variable)?.at as Evidence]);
    }
  }
}

function ownership(declarations: readonly Declaration[], add: Add): void {
  const uses = declarations.flatMap((item) => item.bindings.flatMap(({ target, at, type }) => (target === undefined || type === "service" || target.placeholder !== undefined ? [] : [{ key: `${item.source.account}|${target.kind}|${target.id}`, target, at, owner: item.source.owner }])));
  for (const [, group] of groupBy(uses, (use) => use.key)) {
    const owners = [...new Set(group.map((use) => use.owner))].sort(compareText);
    if (owners.length > 1) add("duplicate_ownership", "conflict", [group[0]?.target.label as string, ...owners], group.map((use) => use.at));
  }
  const routes = declarations.flatMap((item) => item.routes.map((route) => ({ item, route })));
  for (const [, group] of groupBy(routes, ({ item, route }) => `${item.source.account}|${route.pattern}`)) {
    const workers = [...new Set(group.map(({ item }) => item.name))];
    if (workers.length > 1) add("duplicate_route", "conflict", [group[0]?.route.pattern as string, ...workers], group.map(({ route }) => route.at));
  }
}

function sourceOf(files: RepositoryFiles, roots: readonly string[]): readonly { readonly path: string; readonly text: string }[] {
  return files.paths
    .filter((path) => /\.[cm]?tsx?$/u.test(path) && !/\.(?:test|spec|d)\.[cm]?tsx?$/u.test(path) && roots.some((root) => path.startsWith(`${root}/`)))
    .flatMap((path) => {
      const text = files.read(path);
      return text === null ? [] : [{ path, text }];
    });
}

/** `NAME?: Type;` lines in the type roots. Text matching is enough, because only well-known type names are used. */
function declaredTypes(input: ReconcileInput): ReadonlyMap<string, string> {
  const types = new Map<string, string>();
  const roots = [...input.typeRoots, ...input.declarations.flatMap((item) => item.source.sourceRoot ?? [])];
  for (const { text } of sourceOf(input.files, roots)) {
    // Some code spells the Workers AI binding out by its one method instead of importing `Ai`.
    for (const match of text.matchAll(/^[ \t]*([A-Z][A-Z0-9_]*)\??:\s*\{\s*run:/gmu)) types.set(match[1] as string, "Ai");
    for (const match of text.matchAll(/^[ \t]*(?:readonly\s+)?([A-Z][A-Z0-9_]*)\??:\s*([A-Za-z]+)/gmu)) {
      const [, name = "", type = ""] = match;
      if (!types.has(name) || BINDING_TYPES.test(type)) types.set(name, type);
    }
  }
  return types;
}

function exportsClass(text: string, name: string): boolean {
  const word = name.replace(/[^\w]/gu, "");
  if (new RegExp(`export\\s+(?:default\\s+)?(?:abstract\\s+)?class\\s+${word}\\b`, "u").test(text)) return true;
  // `export { Room }`, `export { Impl as Room }` and the same with `from`.
  return [...text.matchAll(/\bexport\s*\{([^}]*)\}/gu)].some((match) => (match[1] as string).split(",").some((item) => item.trim().split(/\s+as\s+/u).at(-1) === word));
}

function normalizePath(path: string): string {
  const parts: string[] = [];
  for (const part of path.split("/")) {
    if (part === "" || part === ".") continue;
    if (part === "..") parts.pop();
    else parts.push(part);
  }
  return parts.join("/");
}
