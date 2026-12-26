/** Work package 2: reading configuration files without running anything, and keeping intent apart from observation. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { buildIntent, type IntentInput } from "../../inventory/intent/build.ts";
import { compareIntent } from "../../inventory/intent/compare.ts";
import { isPlaceholder, type ConfigSource, type Declaration, type RepositoryFiles } from "../../inventory/intent/declaration.ts";
import { parseJsonc } from "../../inventory/intent/jsonc.ts";
import { reconcile, type RuleId } from "../../inventory/intent/reconcile.ts";
import { parseToml } from "../../inventory/intent/toml.ts";
import { readDeployWorkflow } from "../../inventory/intent/workflow.ts";
import { readWrangler } from "../../inventory/intent/wrangler.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { configurationsForMigration, queuesMissingConsumers, workersDependingOn } from "../../inventory/impact.ts";
import { ACCOUNT_A, demoCloud, drawing, fail, find, scan } from "./cloud.ts";

const source = (path: string, extra: Partial<ConfigSource> = {}): ConfigSource => ({ path, role: "product", account: "product", owner: path, ...extra });

test("JSONC: comments, trailing commas and line numbers", () => {
  const { value, lines } = parseJsonc('// top\n{\n  "a": [1, 2,], /* b */\n  "c": { "d": "x // y" },\n}\n');
  assert.deepEqual(value, { a: [1, 2], c: { d: "x // y" } });
  assert.deepEqual([lines.get("a.1"), lines.get("c.d")], [3, 4]);
  for (const broken of ["", "{", "{a:1}", '{"a":1 "b":2}', '{"a":1,"a":2}', "[1,,2]", '"\n"', "{} x", "[".repeat(100) + "]".repeat(100), "/* open"]) assert.throws(() => parseJsonc(broken), { code: "invalid" });
  const polluted = parseJsonc('{"__proto__":{"admin":true}}').value as Record<string, unknown>;
  assert.equal(polluted["admin"], undefined);
  assert.equal(({} as Record<string, unknown>)["admin"], undefined);
});

test("TOML: the parts wrangler uses, and a refusal for the rest", () => {
  const { value, lines } = parseToml('name = "x" # c\nflags = [\n  "a",\n  \'b\',\n]\n[vars]\nN = 1_000\n[[d1_databases]]\nbinding = "DB"\n[[d1_databases]]\nbinding = "DB2"\n[env.prod]\nroute = { pattern = "a/*", zone_name = "a" }\n[[env.prod.queues.consumers]]\nqueue = "q"\n');
  assert.deepEqual(value, { name: "x", flags: ["a", "b"], vars: { N: 1000 }, d1_databases: [{ binding: "DB" }, { binding: "DB2" }], env: { prod: { route: { pattern: "a/*", zone_name: "a" }, queues: { consumers: [{ queue: "q" }] } } } });
  assert.equal(lines.get("d1_databases.1.binding"), 11);
  for (const broken of ["a", "a = ", 'a = "x', "a = 1\na = 2", "[a]\n[a]", 'a = """x"""', "a = 2020-01-01", "a = 1 b = 2", "a = [1 2]", "a = 1\n[a.b]"]) assert.throws(() => parseToml(broken), { code: "invalid" }, broken);
  const polluted = parseToml("[__proto__]\nadmin = true").value as Record<string, unknown>;
  assert.equal(polluted["admin"], undefined);
});

const API = `{
  "name": "api", "main": "src/index.ts", "compatibility_date": "2025-12-01",
  "routes": [{ "pattern": "api.demo.example/*", "zone_name": "demo.example" }],
  "vars": { "ENVIRONMENT": "dev", "REGION": "us" },
  "d1_databases": [{ "binding": "DB", "database_name": "db-dev", "database_id": "00000000-0000-0000-0000-000000000000" }],
  "env": {
    "staging": { "vars": { "ENVIRONMENT": "staging", "SITE": "https://site.demo.example" }, "services": [{ "binding": "AUTH", "service": "auth", "environment": "staging" }] },
    "prod": {
      "vars": { "ENVIRONMENT": "live", "REGION": "eu" },
      "routes": [{ "pattern": "www.demo.example", "custom_domain": true }],
      "d1_databases": [{ "binding": "DB", "database_name": "db-prod", "database_id": "REPLACE_WITH_DB" }],
      "queues": { "producers": [{ "binding": "Q", "queue": "jobs" }], "consumers": [{ "queue": "jobs", "dead_letter_queue": "jobs-dlq", "max_batch_timeout": 5 }] },
      "durable_objects": { "bindings": [{ "name": "ROOM", "class_name": "Room" }] },
      "services": [{ "binding": "AUTH", "service": "auth-prod" }, { "binding": "GHOST", "service": "ghost" }]
    },
    "named": { "name": "custom-name" }
  }
}`;
const AUTH = `name = "auth"\nmain = "src/index.ts"\n[vars]\nREGION = "us"\n[env.staging]\n[env.production]\n[env.prod]\nvars = { REGION = "us" }\n[[env.prod.d1_databases]]\nbinding = "DB"\ndatabase_name = "db-auth"\ndatabase_id = "REPLACE_WITH_DB"\n`;
const WORKFLOW = `on:\n  workflow_dispatch:\n    inputs:\n      env:\n        type: choice\n        options:\n          - staging\n          - prod\n  # wrangler deploy --env commented\njobs:\n  x:\n    steps:\n      - run: pnpm --filter @demo/auth exec wrangler deploy --env "$TARGET"\n      - run: pnpm --filter @demo/api exec wrangler deploy --env prod\n      - run: pnpm --filter @demo/api exec wrangler deploy --env nowhere\n      - run: npx wrangler deploy --dry-run\n`;
const FILES: Record<string, string> = {
  "api/wrangler.jsonc": API, "auth/wrangler.toml": AUTH, "deploy.yml": WORKFLOW,
  "api/src/index.ts": 'export default { fetch(_: Request, env: Env) { env.DB; env.AI.run("m", {}); env.API_KEY; env.Q; } };\n// env.IGNORED\n',
  "api/src/env.ts": "interface Env {\n  DB: D1Database;\n  AI?: { run: () => void };\n  API_KEY: string;\n}\n",
  "auth/src/index.ts": "export default {};\n",
};
const repository: RepositoryFiles = { commit: "f".repeat(40), paths: Object.keys(FILES), read: (path) => FILES[path] ?? null };
const declarations: readonly Declaration[] = [
  ...readWrangler(source("api/wrangler.jsonc", { sourceRoot: "api/src" }), API),
  ...readWrangler(source("auth/wrangler.toml", { sourceRoot: "auth/src" }), AUTH),
];
const workflows = [readDeployWorkflow("deploy.yml", WORKFLOW)];
const deployTargets = new Map([["@demo/api", "api/wrangler.jsonc"], ["@demo/auth", "auth/wrangler.toml"]]);
const input: IntentInput = { project: "demo-gefi", commit: repository.commit, createdAt: "2026-01-01T00:00:00Z", declarations, workflows, deployTargets, regionVariable: "REGION" };
const declared = (path: string, environment: string | null): Declaration => declarations.find((item) => item.source.path === path && item.environment === environment)!;

test("environment names and inheritance follow wrangler", () => {
  assert.equal(declared("api/wrangler.jsonc", null).name, "api");
  assert.equal(declared("api/wrangler.jsonc", "staging").name, "api-staging");
  assert.equal(declared("api/wrangler.jsonc", "named").name, "custom-name");
  const staging = declared("api/wrangler.jsonc", "staging");
  assert.equal(staging.main, "src/index.ts");
  assert.deepEqual(staging.routes.map((route) => [route.pattern, route.inherited]), [["api.demo.example/*", true]]);
  // Bindings and variables are not inherited, so an environment that omits them has none.
  assert.ok(!staging.bindings.some((binding) => binding.name === "DB"));
  assert.ok(!staging.vars.has("REGION"));
  assert.equal(declared("api/wrangler.jsonc", "prod").bindings.find((binding) => binding.name === "DB")?.at.line, 11);
});

test("placeholders are recognized", () => {
  for (const text of ["REPLACE_WITH_DB", "00000000-0000-0000-0000-000000000000", "0".repeat(32), "<id>", "local-dev-placeholder", "TODO"]) assert.ok(isPlaceholder(text), text);
  for (const text of ["3f2b8c1d4e5f60718293a4b5c6d7e8f9", "gefi-artifacts", "replace"]) assert.ok(!isPlaceholder(text), text);
});

test("the workflow reader takes choices from the file and ignores comments and dry runs", () => {
  const [workflow] = workflows;
  assert.deepEqual(workflow!.steps.map((step) => [step.target, step.environments, step.at.line]), [["@demo/auth", ["staging", "prod"], 13], ["@demo/api", ["prod"], 14], ["@demo/api", ["nowhere"], 15]]);
  const open = readDeployWorkflow("x.yml", 'run: wrangler deploy --env "$X"');
  assert.deepEqual([open.steps, open.unresolved], [[], [{ path: "x.yml", line: 1 }]]);
});

test("the intended graph names its files and never claims an observation", () => {
  const snapshot = buildIntent(input);
  assert.deepEqual([snapshot.plane, snapshot.integration], ["intended", "repository"]);
  const edges = drawing(snapshot);
  for (const expected of [
    "worker:api-prod -has_binding-> binding:DB", "binding:DB -targets-> d1_database:db-prod", "binding:AUTH -targets-> worker:auth-prod",
    "queue_consumer:api-prod consumes jobs -dead_letters_to-> queue:jobs-dlq", "domain:www.demo.example -hosts-> worker:api-prod",
    "config:api/wrangler.jsonc#prod -inherits_from-> config:api/wrangler.jsonc#default", "worker:api-prod -configured_by-> config:deploy.yml",
    "durable_object_namespace:api-prod_Room -implemented_by-> worker:api-prod", "zone:demo.example -owns-> route:api.demo.example/*",
  ]) assert.ok(edges.includes(expected), expected);
  for (const node of snapshot.nodes) {
    assert.equal(node.identity, "declared");
    assert.ok(node.provenance.source === "repository" && node.provenance.path !== undefined && node.provenance.line !== undefined && node.provenance.commit === repository.commit);
    assert.ok(!["deployment", "version", "build"].includes(node.kind), "a file cannot show a deployment");
  }
  // `ghost` is declared by nobody, and the graph says so instead of inventing it.
  const ghost = find(snapshot, "binding", "GHOST").ref;
  assert.equal(snapshot.unresolved.find((item) => item.from === ghost)?.status, "missing");
  // `auth` with a separate environment could mean two Workers, so no edge is drawn to either.
  assert.ok(snapshot.unresolved.some((item) => item.edge === "targets" && item.targetKind === "worker" && item.status === "ambiguous"));
  assert.ok(!edges.includes("binding:AUTH -targets-> worker:auth"));
  assert.equal(buildIntent(input).digest, snapshot.digest);
});

test("one placeholder used twice does not merge two databases", () => {
  const snapshot = buildIntent(input);
  assert.equal(snapshot.nodes.filter((node) => node.kind === "d1_database").length, 3);
});

test("engineering questions work on the intended plane", () => {
  const snapshot = buildIntent(input);
  const graph = new ResourceGraph(snapshot);
  const database = find(snapshot, "d1_database", "db-prod").ref;
  assert.deepEqual(workersDependingOn(graph, database).items.map((item) => item.resource.label), ["api-prod"]);
  assert.deepEqual(configurationsForMigration(graph, database).items.map((item) => [item.resource.label, item.rule]), [
    ["api/wrangler.jsonc#default", "inherited_configuration"], ["api/wrangler.jsonc#prod", "declares_the_resource"], ["deploy.yml", "declares_a_dependent"],
  ]);
  assert.deepEqual(queuesMissingConsumers(graph).items.map((item) => [item.resource.label, item.rule]), [["jobs-dlq", "dead_letter_queue_without_consumer"]]);
  // The ambiguous `auth` binding of staging might mean any Worker, and `auth-prod` is used by one already.
  const auth = workersDependingOn(graph, find(snapshot, "d1_database", "db-auth").ref);
  assert.deepEqual([auth.items.map((item) => item.resource.label), auth.status], [["api-prod", "auth-prod"], "partial"]);
  const damaged = new ResourceGraph(buildIntent({ ...input, unreadable: [{ path: "web/wrangler.jsonc", account: "product" }] }));
  assert.equal(workersDependingOn(damaged, database).status, "partial");
});

test("reconciliation reports each kind of defect with file and line", () => {
  const findings = reconcile({ declarations, workflows, deployTargets, domains: [], files: repository, typeRoots: [], regionVariable: "REGION", environmentVariables: ["ENVIRONMENT"] });
  const subjects = (rule: RuleId): string[] => findings.filter((item) => item.rule === rule).map((item) => item.subjects.join(" "));
  assert.deepEqual(subjects("environment_name_conflict"), ["prod production"]);
  assert.deepEqual(subjects("environment_label_differs"), ["api/wrangler.jsonc#prod ENVIRONMENT=live"]);
  assert.deepEqual(subjects("service_environment_mismatch"), ["api/wrangler.jsonc#staging AUTH binds auth deploys as auth-staging"]);
  assert.deepEqual(subjects("service_not_declared"), ["api/wrangler.jsonc#prod GHOST ghost"]);
  assert.deepEqual(subjects("shared_placeholder"), ["REPLACE_WITH_DB api/wrangler.jsonc#prod DB auth/wrangler.toml#prod DB"]);
  assert.deepEqual(subjects("binding_never_declared"), ["api/wrangler.jsonc AI Ai"]);
  assert.deepEqual(subjects("value_never_declared"), ["api/wrangler.jsonc API_KEY"]);
  assert.deepEqual(subjects("binding_missing_in_environment"), ["api/wrangler.jsonc DB staging named", "api/wrangler.jsonc Q default staging named"]);
  assert.deepEqual(subjects("durable_object_without_migration"), ["api/wrangler.jsonc#prod Room"]);
  assert.deepEqual(subjects("implementation_missing"), ["api/wrangler.jsonc#prod class Room", "api/wrangler.jsonc#prod queue handler"]);
  assert.deepEqual(subjects("deploys_unknown_target"), ["@demo/api nowhere"]);
  assert.deepEqual(subjects("no_deployment_path"), ["api/wrangler.jsonc#named custom-name", "api/wrangler.jsonc#staging api-staging", "auth/wrangler.toml#production auth-production"]);
  assert.deepEqual(subjects("undeclared_hostname"), ["site.demo.example api/wrangler.jsonc#staging SITE"]);
  assert.deepEqual(subjects("residency_not_enforced"), ["api/wrangler.jsonc#prod eu db-prod"]);
  assert.deepEqual(subjects("cross_region_dependency"), ["api/wrangler.jsonc#prod eu AUTH auth-prod us"]);
  assert.deepEqual(subjects("duplicate_route"), ["api.demo.example/* api api-staging custom-name"]);
  assert.ok(findings.every((item) => item.evidence.length > 0 && item.evidence.every((at) => at.line >= 1)));
});

test("names, owners and roles are compared across files", () => {
  const legacy = readWrangler(source("wrangler.jsonc", { role: "legacy", owner: "old" }), '{ "name": "api", "d1_databases": [{ "binding": "X", "database_name": "s", "database_id": "real-id" }] }');
  const other = readWrangler(source("b.jsonc", { owner: "new" }), '{ "name": "b", "d1_databases": [{ "binding": "X", "database_name": "s", "database_id": "real-id" }] }');
  const rules = reconcile({ declarations: [...declarations, ...legacy, ...other], workflows: [], deployTargets, domains: [], files: repository, typeRoots: [], environmentVariables: [] }).map((item) => item.rule);
  for (const rule of ["legacy_configuration", "duplicate_name", "duplicate_ownership"] as const) assert.ok(rules.includes(rule), rule);
});

test("intended and observed are compared side by side, and a failed read is unknown", async () => {
  const text = '{ "name": "worker-a", "compatibility_date": "2025-12-02", "d1_databases": [{ "binding": "DB", "database_name": "db-a", "database_id": "x" }], "r2_buckets": [{ "binding": "OLD", "bucket_name": "bucket-z" }], "queues": { "producers": [{ "binding": "Q", "queue": "queue-z" }] }, "env": {} }';
  const intended = buildIntent({ ...input, declarations: readWrangler(source("w.jsonc"), text), workflows: [] });
  const options = { accounts: { product: "acct-a" }, environments: ["default"] };
  const compare = async (cloud = demoCloud()): Promise<ReturnType<typeof compareIntent>> => compareIntent(intended, (await scan({ cloud })).snapshot, options);
  const result = await compare();
  assert.deepEqual(result.rows.map((row) => [row.label, row.status]), [["db-a", "matches"], ["queue-z", "absent"], ["bucket-z", "unknown"], ["worker-a", "differs"]], "the bucket list shows the default jurisdiction only");
  const worker = result.rows.at(-1)!;
  assert.deepEqual(worker.fields[0], { field: "compatibility_date", intended: "2025-12-02", observed: "2025-12-01" });
  assert.deepEqual(worker.fields.find((field) => field.field === "bindings_missing")?.intended, ["queue:Q", "r2_bucket:OLD"]);
  assert.ok(!JSON.stringify(worker.fields).includes("API_KEY"));
  assert.ok(result.undeclared.some((item) => item.label === "site-a") && !result.undeclared.some((item) => item.label === "@cf/demo/model"));

  const cloud = demoCloud();
  cloud.fault = ({ operation }) => (operation === "r2.list" || operation === "workers.settings" ? fail("denied") : undefined);
  const partial = await compare(cloud);
  assert.equal(partial.rows.find((row) => row.label === "bucket-z")?.status, "unknown");
  assert.ok(!partial.rows.at(-1)!.fields.some((field) => field.field.startsWith("bindings")));
  assert.ok(!partial.conclusive);
  assert.throws(() => compareIntent(intended, intended, options), { code: "invalid" });
  assert.equal(cloud.calls.every((call) => call.path["account_id"] === undefined || call.path["account_id"] === ACCOUNT_A), true);
});
