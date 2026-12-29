import assert from "node:assert/strict";
import { test } from "node:test";
import { sha256 } from "../../plans/core.ts";
import { importPulumi, importTerraform, parseJsonc, readWranglerConfig } from "../../plans/imports.ts";
import { copy, fixture, refuses } from "./helpers.ts";

const { account, zone, terraform, pulumi } = fixture("iac.json");
const scope = {
  accountDigest: sha256(account), zoneDigests: [sha256(zone)],
  refs: { "cloudflare_dns_record.app": "ref-dns", "cloudflare_workers_kv_namespace.cache": "ref-kv", "urn:pulumi:dev::demo::cloudflare:index/dnsRecord:DnsRecord::app": "ref-dns" },
};
/** The fixture with one thing changed. */
function altered(source: unknown, change: (plan: any) => void): unknown {
  const plan = copy(source);
  change(plan);
  return plan;
}
const tf = (change: (plan: any, first: any) => void) => () => importTerraform(altered(terraform, (plan) => change(plan, plan.resource_changes[0])), scope);
const pu = (change: (step: any, preview: any) => void) => () => importPulumi(altered(pulumi, (preview) => change(preview.steps[1], preview)), scope);

test("a sanitized Terraform plan becomes typed changes without provider IDs", () => {
  const found = importTerraform(terraform, scope);
  assert.deepEqual(found.changes.map((item) => [item.ref, item.kind, item.action]), [["ref-dns", "dns_record", "update"], ["ref-kv", "kv_namespace", "create"]]);
  assert.deepEqual(found.changes[0]!.desired, { type: "CNAME", name: "app.demo.example", content: "worker-b.demo.example", ttl: 120, proxied: true });
  assert.equal(found.unchanged, 1);
  for (const id of [account, zone]) assert.equal(JSON.stringify(found).includes(id), false);
  assert.equal(importTerraform(altered(terraform, (plan) => plan.resource_changes.reverse()), scope).source.digest, found.source.digest);
});

test("a Pulumi preview gives the same change as Terraform", () => {
  assert.deepEqual(importPulumi(pulumi, scope).changes[0], importTerraform(terraform, scope).changes[0]);
});

test("Terraform plans that hide or exceed something are refused", () => {
  refuses("hidden_replacement", tf((_plan, first) => (first.change.actions = ["delete", "create"])));
  refuses("hidden_replacement", tf((_plan, first) => (first.change.replace_paths = [["name"]])));
  refuses("remote_changed", tf((plan) => (plan.resource_drift = [{ address: "x" }])));
  refuses("import_not_sanitized", tf((plan) => (plan.prior_state = {})));
  refuses("import_not_sanitized", tf((plan) => (plan.variables = {})));
  refuses("import_not_sanitized", tf((_plan, first) => (first.change.after_sensitive = { content: true })));
  refuses("import_incomplete", tf((plan) => (plan.complete = false)));
  refuses("import_version_unsupported", tf((plan) => (plan.format_version = "2.0")));
  refuses("import_value_unknown", tf((_plan, first) => (first.change.after_unknown = { content: true })));
  refuses("import_field_unsupported", tf((_plan, first) => (first.change.after.new_setting = 1)));
  refuses("import_type_unsupported", tf((_plan, first) => (first.type = "cloudflare_api_token")));
  refuses("import_type_unsupported", tf((_plan, first) => (first.provider_name = "registry.terraform.io/other/cloudflare")));
  refuses("import_target_unknown", tf((_plan, first) => (first.address = "cloudflare_dns_record.other")));
  refuses("wrong_account", tf((plan) => (plan.resource_changes[1].change.after.account_id = "f".repeat(32))));
  refuses("wrong_zone", tf((_plan, first) => (first.change.after.zone_id = "f".repeat(32))));
  refuses("unsupported_action", tf((_plan, first) => (first.change.actions = ["forget"])));
  refuses("unsupported_action", tf((_plan, first) => (first.previous_address = "cloudflare_dns_record.old")));
  refuses("secret_in_input", tf((_plan, first) => (first.change.after.content = "bearer abcdefghijklmnop")));
});

test("a tool cannot change by update what only a new resource can have", () => {
  const database = (after: object, scopeOf = scope): unknown => importTerraform(altered(terraform, (plan) => {
    plan.resource_changes = [{ ...plan.resource_changes[1], type: "cloudflare_d1_database", change: { actions: ["update"], before: { name: "db-a", jurisdiction: "eu" }, after: { name: "db-a", jurisdiction: "eu", ...after } } }];
  }), scopeOf);
  assert.equal((database({}) as any).changes[0].action, "update");
  refuses("hidden_replacement", () => database({ jurisdiction: "us" }));
  refuses("hidden_replacement", () => database({ name: "db-b" }));
});

test("the remaining Terraform forms are skipped or refused", () => {
  refuses("hidden_replacement", tf((_plan, first) => (first.change.actions = ["create", "delete"])));
  refuses("import_not_sanitized", tf((_plan, first) => (first.change.before_sensitive = true)));
  refuses("import_incomplete", tf((plan) => (plan.errored = true)));
  refuses("unsupported_action", tf((_plan, first) => (first.change.importing = { id: "x" })));
  refuses("unsupported_action", tf((_plan, first) => (first.deposed = "x")));
  refuses("import_invalid", tf((plan) => delete plan.resource_changes));
  for (const bad of [null, [], "x"]) refuses("import_invalid", () => importTerraform(bad, scope));
  refuses("duplicate_target", () => importTerraform(terraform, { ...scope, refs: { ...scope.refs, "cloudflare_workers_kv_namespace.cache": "ref-dns" } }));
  assert.equal(tf((_plan, first) => (first.change.actions = ["read"]))().changes.length, 1);
  assert.equal(tf((_plan, first) => (first.mode = "data"))().changes.length, 1);
});

test("Pulumi previews that hide or exceed something are refused", () => {
  refuses("hidden_replacement", pu((step) => (step.op = "create-replacement")));
  refuses("hidden_replacement", pu((step) => (step.replaceReasons = ["name"])));
  refuses("secret_in_input", pu((step) => (step.newState.inputs.content = { "4dabf18193072939515e22adb298388d": "x" })));
  refuses("import_not_sanitized", pu((step) => (step.newState.outputs = {})));
  refuses("import_not_sanitized", pu((_step, preview) => (preview.config = {})));
  refuses("import_value_unknown", pu((step) => (step.newState.inputs.content = "04da6b54-80e4-46f7-96ec-b56ff0331ba9")));
  refuses("unsupported_action", pu((step) => (step.op = "import")));
  refuses("import_type_unsupported", pu((step) => (step.newState.type = "cloudflare:index/apiToken:ApiToken")));
  refuses("import_invalid", pu((_step, preview) => (preview.steps = {})));
  for (const op of ["read", "refresh"]) assert.equal(pu((step) => (step.op = op))().changes.length, 0);
  assert.equal(pu((step) => (step.newState.type = "pulumi:providers:cloudflare"))().changes.length, 0);
  assert.equal(pu((step) => Object.assign(step, { op: "create", oldState: null }))().changes[0]!.toolBefore, null);
});

test("a tool cannot hide a scope change or omit the required before-state", () => {
  refuses("import_value_unknown", tf((_plan, first) => (first.change.after_unknown = { zone_id: true })));
  refuses("import_value_unknown", tf((_plan, first) => (first.change.after_unknown = { future_setting: true })));
  refuses("import_invalid", tf((_plan, first) => (first.change.before = null)));
  refuses("import_invalid", pu((step) => (step.newState.type = "cloudflare:index/workersRoute:WorkersRoute")));
  refuses("import_invalid", pu((step) => (step.oldState = null)));
});

test("an empty collection marks nothing as unknown, and a mark inside one still does", () => {
  const whole = importTerraform(terraform, scope).source.digest;
  const unknown = (value: unknown) => tf((_plan, first) => (first.change.after_unknown = value));
  // Terraform writes a list or an object that is wholly known as an empty one, or with `false` inside.
  for (const known of [{ id: true, tags: [] }, { settings: {} }, { tags: [], settings: { nested: {}, list: [[], {}] } }, { data: { flags: [false] } }]) {
    assert.equal(unknown(known)().source.digest, whole);
  }
  for (const bad of [
    { tags: true }, { tags: [true] }, { tags: [false, true] }, { settings: { ipv4_only: true } }, { data: { a: [{}, { b: true }] } },
    { future_setting: { deep: [true] } }, { content: true, tags: [] }, { tags: [], zone_id: true },
    { tags: "true" }, { tags: [1] }, { settings: { a: "yes" } }, { content: null, id: true },
  ]) refuses("import_value_unknown", unknown(bad));
});

const CONFIG = `{
  // The comment marker in "https://x" is part of the text.
  "name": "core", "main": "index.js", "vars": {"LINK": "https://x.example",},
  "env": {"staging": {
    "d1_databases": [{"binding": "DB", "database_name": "db-a", "database_id": "synthetic"}],
    "services": [{"binding": "LOGIN", "service": "login", "environment": "staging"}],
    "queues": {"producers": [{"binding": "JOBS", "queue": "queue-a"}]}, /* one more */
  }},
}`;

test("a Wrangler configuration is read as the environment would be sent", () => {
  const found = readWranglerConfig(CONFIG, "staging");
  assert.equal(found.worker, "core-staging");
  assert.deepEqual(found.bindings, [{ name: "DB", type: "d1_database", target: "db-a" }, { name: "JOBS", type: "queue", target: "queue-a" }, { name: "LOGIN", type: "service", target: "login-staging" }]);
  assert.deepEqual(readWranglerConfig(CONFIG, null).bindings, []);
  assert.equal((parseJsonc(CONFIG) as any).vars.LINK, "https://x.example");
});

test("a Wrangler configuration with a placeholder, a plain secret or an unknown setting is refused", () => {
  refuses("binding_placeholder", () => readWranglerConfig(CONFIG.replace('"synthetic"', '"REPLACE_WITH_ID"'), "staging"));
  refuses("secret_in_input", () => readWranglerConfig(CONFIG.replace('"LINK"', '"API_TOKEN"'), "staging"));
  refuses("config_unsupported", () => readWranglerConfig(CONFIG.replace('"main"', '"unsafe"'), "staging"));
  refuses("environment_missing", () => readWranglerConfig(CONFIG, "prod"));
  refuses("config_invalid", () => readWranglerConfig("{", null));
});
