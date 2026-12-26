/** What discovery hands to Session B's posture check, to plans, and to people. integration: mock */
import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { test } from "node:test";
import { References } from "../../identity/profile.ts";
import { InventoryError } from "../../inventory/errors.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { History, MemoryStore } from "../../inventory/history.ts";
import type { HandleBinding } from "../../inventory/identities.ts";
import { postureInput, type PostureResult } from "../../inventory/posture.ts";
import { coverageReport, coverageTable, PRODUCTS, unreported } from "../../inventory/report.ts";
import type { Scope } from "../../inventory/scope.ts";
import { resourceEvidence, servingOf, type Serving } from "../../inventory/serving.ts";
import { digest } from "../../policy/canonical.ts";
import { assess, type Assessment } from "../../posture/assess.ts";
import { SNAPSHOT, type Section } from "../../posture/model.ts";
import { profileOf } from "../B/world.ts";
import { expectation } from "../B/posture.cases.ts";
import { ACCOUNT_A, CANARY, COMMIT, demoCloud, EPOCH, fail, FakeCloud, find, fixedClock, fullApprovals, scan, scopeA, type Json } from "./cloud.ts";

const profile = profileOf("demo-gefi");
const references = new References(randomBytes(32));
const account = profile.account.id;
const zone = profile.zones[0]!.id;
const idOf = (alias: string): string => profile.resources.find((item) => item.alias === alias)!.id;
const refs = Object.fromEntries(references.all(profile).map((t) => [t.type === "scope" ? t.alias : t.resource.alias, t.ref]));
const bindings: readonly HandleBinding[] = references.all(profile).map((target): HandleBinding => {
  const common = { ref: target.ref, label: target.type === "scope" ? target.alias : target.resource.alias, profile: "reader", env: "dev", accountId: account };
  if (target.type === "scope") return { ...common, kind: target.kind, nativeId: target.kind === "zone" ? zone : account, zoneId: target.kind === "zone" ? zone : null };
  const kind = ({ d1: "d1_database", r2: "r2_bucket", kv: "kv_namespace" } as Readonly<Record<string, string>>)[target.kind] ?? target.kind;
  return { ...common, kind, nativeId: target.resource.id, zoneId: target.resource.zone === null ? null : zone };
});
const scope: Scope = { ...scopeA(), project: "demo-gefi", accounts: [{ alias: "acct-a", id: account, env: "dev", isolation: "dedicated", zones: [{ alias: "zone-a", id: zone }] }] };

function estate(edit: { dns?: Json; ssl?: string; worker?: Json[]; policy?: Json } = {}): FakeCloud {
  const cloud = new FakeCloud()
    .item("accounts.get", account, { id: account, type: "standard" })
    .item("zones.get", zone, { id: zone, name: "example.com", status: "active", type: "full", account: { id: account } })
    .list("workers.list", account, [{ id: idOf("worker-a"), tag: "t1" }, { id: idOf("frozen-a"), tag: "t2" }])
    .list("workers.settings", account, edit.worker ?? [{ type: "d1", name: "DB", database_id: idOf("d1-a") }, { type: "plain_text", name: "MODE", text: CANARY }], idOf("worker-a"))
    .list("workers.domains", account, [{ id: "dom-1", hostname: "admin.example.com", zone_id: zone, service: idOf("worker-a") }])
    .list("d1.list", account, [{ uuid: idOf("d1-a"), name: "db-a", jurisdiction: "eu" }])
    .list("r2.list", account, [{ name: idOf("r2-a"), jurisdiction: "default", location: "WEUR" }])
    .list("kv.list", account, [{ id: idOf("kv-a"), title: "kv-a" }])
    .list("queues.list", account, [{ queue_id: idOf("queue-a"), queue_name: "queue-a" }])
    .list("dns.list", zone, [{ id: idOf("dns-a"), type: "CNAME", name: "app.example.com", content: "origin.elsewhere.example", proxied: true, ...edit.dns }])
    .list("access.policies", account, [{ id: "ap-1", decision: "allow", include: [{ group: { id: CANARY } }], require: [{ auth_method: { auth_method: "mfa" } }], ...edit.policy }])
    .list("access.apps", account, [{ id: idOf("app-a"), type: "self_hosted", domain: "admin.example.com", session_duration: "8h", policies: [{ id: "ap-1", precedence: 1 }] }]);
  for (const [setting, value] of [["ssl", edit.ssl ?? "strict"], ["min_tls_version", "1.2"], ["tls_1_3", "on"], ["always_use_https", "on"], ["automatic_https_rewrites", "on"], ["opportunistic_encryption", "on"]] as const) cloud.item("zone_settings.get", zone, { id: setting, value }, setting);
  return cloud;
}
async function input(cloud = estate(), given = bindings): Promise<PostureResult> {
  const { snapshot } = await scan({ cloud, scope });
  return postureInput({ graph: new ResourceGraph(snapshot), scope, environment: "dev", profileDigest: digest(profile), bindings: given });
}
async function judge(cloud = estate()): Promise<{ result: PostureResult; assessment: Assessment }> {
  const result = await input(cloud);
  return { result, assessment: assess(profile, references, result.snapshot, expectation(refs), EPOCH / 1000 + 60) };
}
const failing = (assessment: Assessment): string[] => assessment.findings.map((item) => `${item.rule} ${item.subject}`).sort();

test("a scan becomes a posture snapshot that the contract and the rules accept", async () => {
  const { result, assessment } = await judge();
  SNAPSHOT(result.snapshot);
  const { sections } = result.snapshot;
  assert.deepEqual(sections.workers.items[0]!.bindings.map((item) => [item.name, item.type, item.ref, item.owned]), [["DB", "d1", refs["d1-a"], true], ["MODE", "plain_text", null, true]]);
  assert.deepEqual(sections.access.items, [{ ref: refs["app-a"], host: "admin.example.com", session_hours: 8, policies: [{ order: 1, decision: "allow", include: ["group"], require_mfa: null }] }]);
  assert.deepEqual(sections.storage.items.map((item) => [item.kind, item.jurisdiction]).sort(), [["d1", "eu"], ["kv", null], ["r2", "none"]]);
  // Only what Cloudflare documents: KV has no jurisdiction, and this bucket has none.
  assert.deepEqual(failing(assessment).filter((item) => !item.startsWith("regional-isolation")), []);
  assert.equal(failing(assessment).length, 2);
  assert.ok(!JSON.stringify(result).includes(CANARY));
});

test("each wrong setting is found by the rule that is meant for it", async () => {
  const cases = [
    [{ dns: { proxied: false } }, "dns-exposure app.example.com#CNAME"],
    [{ dns: { name: "old.example.com" } }, "dns-unexpected old.example.com#CNAME"],
    [{ ssl: "flexible" }, "tls-policy mode"],
    [{ worker: [{ type: "secret_text", name: "OTHER_TOKEN" }] }, "worker-bindings"],
    [{ policy: { include: [{ everyone: {} }] } }, "access-policy admin.example.com#everyone"],
    [{ policy: { decision: "bypass", include: [{ everyone: {} }] } }, "access-policy admin.example.com#bypass"],
  ] as const;
  for (const [change, expected] of cases) {
    const { assessment } = await judge(estate(change as Parameters<typeof estate>[0]));
    assert.ok(failing(assessment).some((item) => item.startsWith(expected)), `${expected}: ${failing(assessment).join(", ")}`);
  }
});

test("nothing that was not read counts as passed", async () => {
  const { result, assessment } = await judge();
  const coverage = Object.fromEntries(Object.entries(result.snapshot.sections).map(([name, section]) => [name, section.coverage]));
  assert.deepEqual(coverage, { dns: "complete", tls: "partial", waf: "partial", access: "complete", api_shield: "partial", workers: "partial", storage: "partial", tokens: "absent", environments: "absent", dependencies: "absent" });
  for (const judgment of assessment.judgments) if (judgment.state === "pass") assert.equal(coverage[judgment.section], "complete", judgment.rule);

  const at = async (code: "denied" | "not_entitled" | "timeout", operations: readonly string[]): Promise<PostureResult> => {
    const cloud = estate();
    cloud.fault = ({ operation }) => (operations.includes(operation) ? fail(code) : undefined);
    return input(cloud);
  };
  const state = (item: PostureResult, section: Section): string => item.snapshot.sections[section].coverage;
  assert.equal(state(await at("denied", ["dns.list"]), "dns"), "denied");
  assert.equal(state(await at("timeout", ["dns.list"]), "dns"), "absent");
  assert.equal(state(await at("not_entitled", ["access.apps", "access.policies"]), "access"), "unentitled");
  assert.equal(state(await at("denied", ["access.policies"]), "access"), "partial", "the apps were read, their policies were not");
});

test("an item without a handle is counted, not shown", async () => {
  const result = await input(estate(), bindings.filter((item) => item.ref !== refs["dns-a"] && item.ref !== refs["d1-a"]));
  assert.deepEqual([result.left_out.dns, result.snapshot.sections.dns.coverage, result.snapshot.sections.dns.items], [1, "partial", []]);
  const [db] = result.snapshot.sections.workers.items[0]!.bindings;
  assert.deepEqual([db!.ref, db!.owned], [null, false], "a binding to a resource of nobody known");
  await assert.rejects(input(estate(), [...bindings, { ...bindings.find((item) => item.ref === refs["d1-a"])!, ref: `ref_${"0".repeat(40)}` }]), (error) => error instanceof InventoryError && error.code === "conflict");
});

const served = async (deployments: Json[], versions: Json[] = [{ id: "v3", number: 3, annotations: { "workers/commit_hash": "3".repeat(40) } }, { id: "v2", number: 2, annotations: { "workers/commit_hash": COMMIT } }, { id: "v1", number: 1 }], fault?: string): Promise<Serving> => {
  const cloud = new FakeCloud().list("workers.list", ACCOUNT_A, [{ id: "worker-a", tag: "t" }]).list("workers.versions", ACCOUNT_A, versions, "worker-a").list("workers.deployments", ACCOUNT_A, deployments, "worker-a");
  cloud.fault = ({ operation }) => (operation === fault ? fail("timeout") : undefined);
  const { snapshot } = await scan({ cloud });
  return servingOf(new ResourceGraph(snapshot), find(snapshot, "worker").ref);
};
const deploy = (created_on: string, ...split: readonly (readonly [string, number])[]): Json => ({ id: `d-${created_on}`, created_on, versions: split.map(([version_id, percentage]) => ({ version_id, percentage })) });

test("the newest upload is not taken for the version that serves", async () => {
  const day = (n: number): string => `2026-01-0${n}T00:00:00Z`;
  const short = ({ active, doubts }: Serving): unknown => [active.map((item) => `${item.number}:${item.percentage}`), doubts];
  assert.deepEqual(short(await served([deploy(day(1), ["v3", 100])])), [["3:100"], []]);
  assert.deepEqual(short(await served([deploy(day(1), ["v2", 100])])), [["2:100"], ["active_version_not_newest"]], "uploaded, but not deployed");
  assert.deepEqual(short(await served([deploy(day(1), ["v3", 100]), deploy(day(2), ["v2", 100])])), [["2:100"], ["active_version_not_newest"]], "rolled back");
  assert.deepEqual(short(await served([deploy(day(1), ["v3", 10], ["v2", 90])])), [["2:90", "3:10"], ["several_active_versions"]]);
  assert.deepEqual(short(await served([deploy(day(1), ["v3", 0], ["v2", 100])])), [["2:100"], ["active_version_not_newest"]], "a version without traffic does not serve");
  assert.deepEqual(short(await served([deploy(day(1), ["v1", 100])])), [["1:100"], ["active_version_not_newest", "build_link_missing"]]);
  assert.deepEqual(short(await served([])), [[], ["active_version_unknown"]]);
  assert.deepEqual(short(await served([deploy(day(1), ["gone", 100])])), [[], ["versions_not_fully_read"]], "it names a version that the list does not have");
  assert.deepEqual(short(await served([deploy(day(1), ["v3", 60])])), [[], ["versions_not_fully_read"]], "shares that do not add up");
  assert.deepEqual(short(await served([deploy(day(1), ["v3", 100])], undefined, "workers.versions")), [[], ["versions_not_fully_read"]]);
  assert.deepEqual((await served([deploy(day(1), ["v3", 100])], undefined, "workers.deployments")).active, []);
});

test("evidence for a plan names its version, and old or unread resources cannot be used", async () => {
  const HOUR = 3_600_000;
  const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
  const cloud = demoCloud();
  const log = new History({ store: new MemoryStore(), maxAgeMs: 24 * HOUR });
  const first = (await scan({ cloud })).snapshot;
  log.append(first);
  cloud.fault = ({ operation }) => (operation === "queues.list" ? fail("timeout") : undefined);
  log.append((await scan({ cloud, clock: fixedClock(EPOCH + HOUR) })).snapshot);
  const worker = resourceEvidence(log, find(first, "worker").ref, at(1));
  assert.deepEqual([worker.state, worker.version, worker.snapshot, worker.chain, worker.revision, worker.usable], ["present", 2, log.versions[1]!.digest, log.versions[1]!.chain, 1, true]);
  assert.deepEqual(worker.serving!.active.map((item) => item.percentage), [90, 10]);
  assert.equal(resourceEvidence(log, find(first, "worker").ref, at(48)).usable, false, "too old");
  const queue = find(first, "queue", "queue-a").ref;
  assert.deepEqual([resourceEvidence(log, queue, at(0)).usable, resourceEvidence(log, queue, at(1)).state, resourceEvidence(log, queue, at(1)).usable], [true, "unknown", false]);
  const site = resourceEvidence(log, find(first, "pages_project").ref, at(1));
  assert.deepEqual([site.serving!.active[0]!.commit, site.usable], [COMMIT, true]);
  log.revoke({ ref: find(first, "worker").ref }, at(1));
  assert.deepEqual([resourceEvidence(log, find(first, "worker").ref, at(1)).state, resourceEvidence(log, find(first, "worker").ref, at(1)).usable], ["not_recorded", false]);
});

test("the coverage report shows every product and claims no total that was not read", async () => {
  assert.deepEqual(unreported(), [], "every operation in use belongs to a product");
  const row = (report: ReturnType<typeof coverageReport>, name: string) => report.products.find((item) => item.product === name)!;
  const plain = coverageReport((await scan()).snapshot);
  assert.equal(plain.products.length, Object.keys(PRODUCTS).length);
  assert.deepEqual([row(plain, "Queues").state, row(plain, "Queues").found, row(plain, "Queues").complete], ["complete", 2, true]);
  assert.deepEqual([row(plain, "R2 buckets").state, row(plain, "R2 buckets").complete], ["partial", false], "other jurisdictions are never listed");
  assert.deepEqual(row(plain, "Worker source").missing, [{ operation: "workers.source", state: "not_attempted", reads: 1 }]);
  assert.equal(row(plain, "D1 schemas and migrations").missing[0]!.state, "approval_required");
  const approved = coverageReport((await scan({ scope: scopeA({ approvals: fullApprovals }), storage: {} })).snapshot);
  assert.equal(row(approved, "Containers").state, "complete");

  const cloud = demoCloud();
  cloud.fault = ({ operation }) => (operation === "workers.list" ? fail("denied") : operation === "vectorize.list" ? fail("not_entitled") : operation === "dns.list" ? fail("timeout") : undefined);
  const broken = coverageReport((await scan({ cloud })).snapshot);
  assert.deepEqual(["Workers", "Worker bindings", "Vectorize indexes", "DNS records"].map((name) => [row(broken, name).state, row(broken, name).complete]), [["denied", false], ["denied", false], ["not_available", false], ["failed", false]]);
  assert.match(coverageTable(broken), /\| Workers \| denied \| at least 0 \|/u);
  assert.ok(!JSON.stringify([plain, broken]).includes(CANARY) && !/ref_[0-9a-f]{40}/u.test(JSON.stringify(plain)));
  assert.ok(plain.not_read.includes("Hyperdrive"));
});

test("skips and overrides of WAF rules reach the posture input", async () => {
  const ruleset = { id: "a1".repeat(16) };
  const handle: HandleBinding = { ...bindings.find((item) => item.kind === "dns_record")!, ref: refs["dns-a"]!.replace(/.$/, (end) => (end === "0" ? "1" : "0")), label: "waf-a", kind: "zone_ruleset", nativeId: ruleset.id };
  const cloud = estate()
    .list("rulesets.zone_list", zone, [{ id: ruleset.id, name: "waf", kind: "zone", phase: "http_request_firewall_custom", version: "1" }])
    .item("rulesets.zone_get", zone, { id: ruleset.id, version: "1", rules: [
      { id: "1", action: "skip", enabled: true, action_parameters: { phases: ["http_ratelimit"] } },
      { id: "2", action: "skip", enabled: true, action_parameters: { phases: ["http_request_sbfm"] } },
      { id: "3", action: "execute", enabled: true, action_parameters: { id: "m", overrides: { action: "log" } } },
      { id: "4", action: "execute", enabled: true, action_parameters: { id: "m", overrides: { categories: [{ category: "x", action: "log" }] } } },
      { id: "5", action: "block", enabled: false },
    ] }, ruleset.id); // prettier-ignore
  const { items } = (await input(cloud, [...bindings, handle])).snapshot.sections.waf;
  // A phase that the rules cannot express counts as skipping everything.
  assert.deepEqual(items.map((item) => [item.action, item.skips, item.log_only]), [
    ["skip", ["ratelimit"], false],
    ["skip", ["managed", "ratelimit", "remaining"], false],
    ["execute", [], true],
    ["execute", [], null],
    ["block", [], false],
  ]);
});
