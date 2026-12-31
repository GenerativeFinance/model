/**
 * From a simulated account, through Session C's real adapters, to findings. The labelled configurations below are the
 * data set. The author of the rules wrote the labels. Independent labels are not_run. integration: mock
 */
import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { References } from "../../identity/profile.ts";
import { shortfalls } from "../../inventory/coverage.ts";
import { refFor } from "../../inventory/identity.ts";
import { type Snapshot as Inventory, verifySnapshot } from "../../inventory/snapshot.ts";
import type { Assessment, Finding } from "../../posture/assess.ts";
import { assessInventory, fromInventory, hoursOf, type InventoryNames } from "../../posture/from-inventory.ts";
import { problems, validate } from "../../posture/review.ts";
import { conclusion, unavailable, VALUES } from "../../posture/unavailable.ts";
import { JURISDICTIONS } from "../../storage/read/index.ts";
import { fail, FakeCloud, fixedClock, type Json, scan } from "../C/cloud.ts";
import { type E, expectation, type Refs } from "./posture.cases.ts";
import { NOW, profileOf } from "./world.ts";

const profile = profileOf("demo-gefi");
const references = new References(randomBytes(32));
const refs: Refs = Object.fromEntries(references.all(profile).map((t) => [t.type === "scope" ? t.alias : t.resource.alias, t.ref]));
const id = (alias: string): string => profile.resources.find((r) => r.alias === alias)!.id;
const [A, Z] = [profile.account.id, profile.zones[0]!.id];
const names: InventoryNames = { account: "main", zones: { "zone-a": "shop" } };
const rules = { verifySnapshot, shortfalls, refFor };
const scope = { project: "demo-gefi", profile: "reader", policyRevision: "p1", revoked: false, accounts: [{ alias: "main", id: A, env: "dev", isolation: "dedicated" as const, zones: [{ alias: "shop", id: Z }] }], approvals: { confirmedOperations: ["registrar.list", "containers.list", "r2.get"] } };
const TLS = { ssl: "strict", min_tls_version: "1.2", tls_1_3: "on", always_use_https: "on", automatic_https_rewrites: "on", opportunistic_encryption: "on" };

/** An account in which the rules find nothing wrong. */
function good(): FakeCloud {
  const cloud = new FakeCloud();
  cloud.item("accounts.get", A, { id: A, type: "standard" }).item("zones.get", Z, { id: Z, name: "example.com", status: "active", type: "full", account: { id: A } });
  for (const [setting, value] of Object.entries(TLS)) cloud.item("zone_settings.get", Z, { id: setting, value }, setting);
  return cloud
    .list("workers.list", A, [{ id: id("worker-a") }, { id: id("frozen-a") }])
    .list("workers.settings", A, [{ type: "queue", name: "JOBS", queue_name: "jobs" }, { type: "plain_text", name: "MODE" }, { type: "d1", name: "DB", database_id: id("d1-a") }], id("worker-a"))
    .list("workers.settings", A, [], id("frozen-a"))
    .list("workers.domains", A, [{ id: "dom-1", hostname: "admin.example.com", zone_id: Z, service: id("worker-a"), enabled: true }])
    .list("queues.list", A, [{ queue_id: id("queue-a"), queue_name: "jobs", settings: {} }])
    .list("d1.list", A, [{ uuid: id("d1-a"), name: "main", jurisdiction: "eu" }])
    .list("dns.list", Z, [{ id: id("dns-a"), type: "CNAME", name: "app.example.com", content: "shop.pages.dev", proxied: true }, { id: "rec-2", type: "A", name: "api.example.com", content: "203.0.113.1", proxied: true }, { id: "rec-3", type: "TXT", name: "example.com", content: "v=spf1 -all", proxied: false }])
    .list("access.policies", A, [{ id: "ap-1", decision: "allow", include: [{ group: { id: "g" } }], require: [{ auth_method: { auth_method: "mfa" } }] }])
    .list("access.apps", A, [{ id: id("app-a"), type: "self_hosted", domain: "admin.example.com", session_duration: "8h", policies: [{ id: "ap-1", reusable: true }] }])
    .list("api_shield.operations", Z, [{ operation_id: "op-1", method: "GET", endpoint: "/v1/items" }]);
}
const expectFor = (edit: (e: E) => void = () => {}): E => {
  const e = expectation(refs);
  Object.assign(e, { waf_hosts: [], bindings: [{ worker: refs["worker-a"]!, names: ["JOBS", "MODE", "DB"] }, { worker: refs["frozen-a"]!, names: [] }] });
  edit(e);
  return e;
};
const clock = fixedClock(NOW * 1000);
const read = async (cloud: FakeCloud): Promise<Inventory> => (await scan({ cloud, scope, clock })).snapshot;
async function run(edit: (c: FakeCloud) => void = () => {}, more?: (e: E) => void) {
  const cloud = good();
  edit(cloud);
  return assessInventory(profile, references, names, await read(cloud), rules, expectFor(more), NOW + 60);
}
const found = (a: Assessment): string[] => a.findings.map((f) => `${f.rule} ${f.subject}`).sort();
const state = (a: Assessment, rule: string): string => a.judgments.find((j) => j.rule === rule)!.state;
const dns = (c: FakeCloud): Json[] => c.rows("dns.list", Z);
const app = (c: FakeCloud): Json => c.rows("access.apps", A)[0]!;
const policy = (c: FakeCloud): Json => c.rows("access.policies", A)[0]!;
const setting = (name: string, value: string) => (c: FakeCloud) => void c.item("zone_settings.get", Z, { id: name, value }, name);
const ruleset = (phase: string, rules: Json[], owner: "zone" | "account" = "zone") => (c: FakeCloud): void => {
  const [rows, get, at, kind] = owner === "zone" ? (["rulesets.zone_list", "rulesets.zone_get", Z, "zone"] as const) : (["rulesets.account_list", "rulesets.account_get", A, "root"] as const);
  c.rows(rows, at).push({ id: `rs-${phase}-${owner}`, kind, phase, version: "1" });
  c.item(get, at, { id: `rs-${phase}-${owner}`, version: "1", rules }, `rs-${phase}-${owner}`);
};
const CUSTOM = "http_request_firewall_custom";

/** What must be found, exactly. An empty list: nothing may be. */
const CASES: readonly [name: string, edit: (c: FakeCloud) => void, expected: readonly string[], more?: (e: E) => void][] = [
  ["nothing wrong", () => {}, []],
  ["a record past the proxy", (c) => void (dns(c)[1]!["proxied"] = false), ["dns-exposure api.example.com#A"]],
  ["two addresses of one name, both past the proxy, are one finding", (c) => { dns(c)[1]!["proxied"] = false; dns(c).push({ id: "rec-4", type: "A", name: "api.example.com", content: "203.0.113.9", proxied: false }); }, ["dns-exposure api.example.com#A"]],
  ["an open record with the origin of a hidden one", (c) => void dns(c).push({ id: "rec-4", type: "A", name: "mail.example.com", content: "203.0.113.1", proxied: false }), ["dns-origin-leak mail.example.com#A"]],
  ["an open record with the stand-in address of a hidden one", (c) => void dns(c).push({ id: "rec-4", type: "A", name: "mail.example.com", content: "192.0.2.1", proxied: false }, { id: "rec-5", type: "A", name: "app.example.com", content: "192.0.2.1", proxied: true }), []],
  ["an open record with an origin of its own", (c) => void dns(c).push({ id: "rec-4", type: "A", name: "mail.example.com", content: "203.0.113.2", proxied: false }), []],
  ["a name that nobody listed", (c) => void dns(c).push({ id: "rec-4", type: "CNAME", name: "old.example.com", content: "x.example.net", proxied: true }), ["dns-unexpected old.example.com#CNAME"]],
  ["encryption without a check", setting("ssl", "full"), ["tls-policy mode"]],
  ["origin pull is as strict", setting("ssl", "origin_pull"), []],
  ["an old TLS version", setting("min_tls_version", "1.0"), ["tls-policy min-version"]],
  ["no redirect to HTTPS", setting("always_use_https", "off"), ["tls-policy always-https"]],
  ["a WAF phase without any rule", ruleset(CUSTOM, [{ action: "block", expression: "true" }]), ["waf-coverage app.example.com#managed", "waf-coverage app.example.com#ratelimit"], (e) => void (e.waf_hosts = ["app.example.com"])],
  ["a WAF rule that is off", ruleset(CUSTOM, [{ action: "block", enabled: false }]), ["waf-coverage app.example.com#custom"], (e) => { e.waf_hosts = ["app.example.com"]; e.waf_phases = ["custom"]; }],
  ["a WAF rule that only logs", ruleset(CUSTOM, [{ action: "log" }], "account"), ["waf-coverage app.example.com#custom"], (e) => { e.waf_hosts = ["app.example.com"]; e.waf_phases = ["custom"]; }],
  ["an application open to everybody", (c) => void (policy(c)["include"] = [{ everyone: {} }]), ["access-policy admin.example.com#everyone"]],
  ["a bypass for everybody", (c) => void (policy(c)["decision"] = "bypass", policy(c)["include"] = [{ everyone: {} }]), ["access-policy admin.example.com#bypass"]],
  // False alarms that the rules used to give, and mistakes that they used to miss.
  ["everybody, as long as they are in a group", (c) => void (policy(c)["include"] = [{ everyone: {} }], policy(c)["require"] = [{ group: { id: "g" } }, { auth_method: { auth_method: "mfa" } }]), []],
  ["everybody in one country", (c) => void (policy(c)["include"] = [{ everyone: {} }], policy(c)["require"] = [{ geo: { country_code: "DE" } }, { auth_method: { auth_method: "mfa" } }]), ["access-policy admin.example.com#everyone"]],
  ["everybody except a few", (c) => void (policy(c)["include"] = [{ everyone: {} }], policy(c)["exclude"] = [{ group: { id: "g" } }]), ["access-policy admin.example.com#everyone"]],
  ["a bypass for everybody at one address is still a bypass", (c) => void (policy(c)["decision"] = "bypass", policy(c)["include"] = [{ everyone: {} }], policy(c)["require"] = [{ ip: { ip: "192.0.2.1/32" } }]), ["access-policy admin.example.com#bypass"]],
  ["any service token, if its caller has an address", (c) => void (policy(c)["decision"] = "non_identity", policy(c)["include"] = [{ any_valid_service_token: {} }], policy(c)["require"] = [{ ip: { ip: "192.0.2.1/32" } }]), []],
  ["a policy with sessions of weeks in an application with short ones", (c) => void (policy(c)["session_duration"] = "730h"), ["access-policy admin.example.com#session"]],
  ["a policy with short sessions in an application with long ones", (c) => void (policy(c)["session_duration"] = "1h", app(c)["session_duration"] = "730h"), []],
  ["an alias that proves something to a mail provider", (c) => void dns(c).push({ id: "rec-4", type: "CNAME", name: "k1._domainkey.example.com", content: "dkim.example.net", proxied: false }), [], (e) => void e.hosts.push("k1._domainkey.example.com")],
  ["an address under a name that only looks like a proof", (c) => void dns(c).push({ id: "rec-4", type: "A", name: "k1._domainkey.example.com", content: "203.0.113.8", proxied: false }), ["dns-exposure k1._domainkey.example.com#A"], (e) => void e.hosts.push("k1._domainkey.example.com")],
  ["a database of the account that the project does not own", (c) => { c.rows("d1.list", A).push({ uuid: "other-db", name: "other", jurisdiction: "eu" }); c.rows("workers.settings", A, id("worker-a")).push({ type: "d1", name: "DB2", database_id: "other-db" }); }, ["worker-bindings DB2#foreign"], (e) => void e.bindings[0]!.names.push("DB2")],
  ["any service token", (c) => void (policy(c)["decision"] = "non_identity", policy(c)["include"] = [{ any_valid_service_token: {} }]), ["access-policy admin.example.com#any-token-1"]],
  ["no second factor", (c) => void (policy(c)["require"] = []), ["access-policy admin.example.com#mfa-1"]],
  ["a session of weeks", (c) => void (app(c)["session_duration"] = "730h"), ["access-policy admin.example.com#session"]],
  ["a host without an application", (c) => void c.list("access.apps", A, []), ["access-policy admin.example.com#application"]],
  ["a binding that nobody listed", (c) => void c.rows("workers.settings", A, id("worker-a")).push({ type: "r2_bucket", name: "FILES", bucket_name: id("r2-a") }), ["worker-bindings FILES#unexpected"]],
  ["a secret in a plain variable", (c) => void c.rows("workers.settings", A, id("worker-a")).push({ type: "plain_text", name: "API_KEY" }), ["worker-bindings API_KEY#plaintext"], (e) => void e.bindings[0]!.names.push("API_KEY")],
  ["a database outside the jurisdiction", (c) => void (c.rows("d1.list", A)[0]!["jurisdiction"] = "default"), ["binding-residency DB#residency", "regional-isolation jurisdiction"]],
  ["a key-value store cannot keep data in a jurisdiction", (c) => void c.list("kv.list", A, [{ id: id("kv-a"), title: "cache" }]), ["regional-isolation jurisdiction"]],
];

test("labelled accounts: each gives exactly its findings", async (t) => {
  for (const [name, edit, expected, more] of CASES) {
    const { assessment } = await run(edit, more);
    assert.deepEqual(found(assessment), expected, name);
  }
  t.diagnostic(`${CASES.length} accounts, ${CASES.reduce((n, [, , e]) => n + e.length, 0)} labelled findings. The labels are the author's own.`);
});

test("what the inventory cannot say is never counted as good", async () => {
  const { assessment, source } = await run();
  assert.equal(source.integration, "mock");
  // Nothing is found, and still no rule about these may pass.
  for (const rule of ["tls-policy", "storage-public", "worker-bindings", "token-privilege", "environment-inheritance", "dependency-advisory", "api-shield", "dns-dangling", "access-policy"]) assert.equal(state(assessment, rule), "not_assessed", rule);
  for (const rule of ["dns-exposure", "dns-unexpected"]) assert.equal(state(assessment, rule), "pass", rule);
  assert.deepEqual(assessment.coverage.sections, { dns: "complete", tls: "complete", waf: "complete", access: "complete", api_shield: "partial", workers: "complete", storage: "partial", tokens: "absent", environments: "absent", dependencies: "absent" });
  // A rule whose hosts are unknown, or one behind a skip, neither protects nor fails to.
  for (const rows of [[{ action: "block" }], [{ action: "skip" }, { action: "block" }]]) {
    const { assessment: a } = await run(ruleset(CUSTOM, rows), (e) => { e.waf_hosts = ["app.example.com"]; e.waf_phases = ["custom"]; });
    assert.deepEqual([found(a), state(a, "waf-coverage")], [[], "not_assessed"]);
  }
});

test("a read that failed or was cut short never gives a pass", async () => {
  const cases: [string, string, "denied" | "timeout", string][] = [
    ["dns.list", "dns", "denied", "dns-unexpected"], ["zones.get", "dns", "denied", "dns-exposure"], ["rulesets.zone_list", "waf", "denied", "waf-coverage"], ["rulesets.account_list", "waf", "timeout", "waf-coverage"], ["access.apps", "access", "denied", "access-policy"], ["access.policies", "access", "denied", "access-policy"],
    ["workers.list", "workers", "denied", "worker-bindings"], ["workers.settings", "workers", "denied", "worker-bindings"], ["d1.list", "storage", "denied", "regional-isolation"],
  ];
  for (const [operation, section, code, rule] of cases) {
    const { assessment } = await run((c) => void (c.fault = (r) => (r.operation === operation ? fail(code) : undefined)), (e) => void (e.waf_hosts = section === "waf" ? ["app.example.com"] : []));
    assert.notEqual(assessment.coverage.sections[section as "dns"], "complete", operation);
    assert.equal(state(assessment, rule), "not_assessed", operation);
    assert.deepEqual(found(assessment), [], `${operation}: a gap is no finding either`);
  }
  // Half of a list. What was seen is judged, and the rest stays open.
  const half = await run((c) => {
    c.pageSize = 1;
    dns(c)[0]!["proxied"] = false;
    c.fault = (r, n) => (r.operation === "dns.list" && n > 1 ? fail("denied") : undefined);
  });
  assert.equal(half.assessment.coverage.sections.dns, "partial");
  assert.deepEqual(found(half.assessment), ["dns-exposure app.example.com#CNAME"]);
  assert.equal(state(half.assessment, "dns-unexpected"), "not_assessed");
});

test("something that cannot be shown lowers the coverage and is counted", async () => {
  const omitted = async (edit: (c: FakeCloud) => void) => { const { source, assessment } = await run(edit); return [source.omitted.map((o) => `${o.section} ${o.why} ${o.count}`), assessment.coverage.sections, found(assessment)] as const; };
  const cases: [string, (c: FakeCloud) => void, string, "dns" | "waf" | "access" | "workers" | "storage"][] = [
    ["a Worker that the profile does not list", (c) => { c.rows("workers.list", A).push({ id: "stranger" }); c.list("workers.settings", A, [], "stranger"); }, "workers not_in_profile 1", "workers"],
    ["a database that the profile does not list", (c) => void c.rows("d1.list", A).push({ uuid: "x", name: "x", jurisdiction: "eu" }), "storage not_in_profile 1", "storage"],
    ["a record of a rare type", (c) => void dns(c).push({ id: "rec-9", type: "HTTPS", name: "app.example.com", content: "x" }), "dns not_representable 1", "dns"],
    ["an application for a path", (c) => void (app(c)["domain"] = "admin.example.com/private"), "access not_representable 1", "access"],
    ["a selector of unclear reach", (c) => void (policy(c)["include"] = [{ login_method: { id: "x" } }]), "access not_representable 1", "access"],
    ["a policy that was not listed", (c) => void ((app(c)["policies"] as Json[]).push({ id: "gone", reusable: true })), "access not_representable 1", "access"],
    ["an unknown phase", ruleset("http_request_future", []), "waf not_representable 1", "waf"],
    ["an unknown action", ruleset(CUSTOM, [{ action: "block" }, { action: "vanish" }]), "waf not_representable 1", "waf"],
    ["rules that could not be read", (c) => { ruleset(CUSTOM, [])(c); c.fault = (r) => (r.operation === "rulesets.zone_get" ? fail("denied") : undefined); }, "waf not_read 1", "waf"],
  ];
  for (const [name, edit, line, section] of cases) {
    const [lines, sections, findings] = await omitted(edit);
    assert.deepEqual(lines, [line], name);
    assert.equal(sections[section], "partial", name);
    assert.ok(!findings.some((f) => f.includes("#application")), `${name}: no false alarm about what is missing`);
  }
});

test("a binding whose target is unknown is open, not foreign", async () => {
  for (const edit of [(c: FakeCloud) => void c.rows("workers.settings", A, id("worker-a")).push({ type: "d1", name: "DB2", database_id: "unlisted" }), (c: FakeCloud) => void (c.fault = (r) => (r.operation === "queues.list" ? fail("denied") : undefined))]) {
    const { assessment } = await run(edit, (e) => void e.bindings[0]!.names.push("DB2"));
    assert.deepEqual(found(assessment), []);
    assert.ok(assessment.judgments.find((j) => j.rule === "worker-bindings")!.unknown.some((u) => u.endsWith("#foreign")));
  }
});

test("the inventory of another project, plane, environment or time is refused, and so is an edited one", async () => {
  const inventory = await read(good());
  const convert = (raw: unknown, p = profile, n = names) => () => fromInventory(p, references, n, raw, rules);
  const copy = (edit: (i: any) => void): unknown => { const c = structuredClone(inventory); edit(c); return c; };
  assert.throws(convert(copy((i) => void (i.nodes[0].label = "other"))), { code: "integrity_failed" });
  assert.throws(convert(copy((i) => void (i.integration = "live"))), { code: "integrity_failed" }, "a simulation does not become real");
  assert.throws(convert(null), { code: "integrity_failed" });
  assert.throws(convert(inventory, profileOf("demo-two")), { code: "profile_conflict" });
  assert.throws(convert(inventory, profileOf("demo-gefi", "prod")), { code: "profile_conflict" });
  assert.throws(convert(inventory, profile, { account: "other", zones: names.zones }), { code: "profile_conflict" });
  assert.throws(convert(inventory, profile, { account: "main", zones: {} }), { code: "profile_conflict" });
  assert.throws(convert(inventory, profile, { account: "main", zones: { "zone-a": "shop", "zone-b": "shop" } }), { code: "profile_conflict" }, "one zone under two names");
  const trusting = { ...rules, verifySnapshot: (v: unknown) => v as Inventory };
  const mixed = copy((i) => void (i.accounts[0].zoneEnvs[0] = "prod"));
  assert.throws(() => fromInventory(profile, references, names, mixed, trusting), { code: "profile_conflict" });
  for (const edit of [(i: any) => void (i.plane = "intended"), (i: any) => void (i.integration = "repository")]) assert.throws(() => fromInventory(profile, references, names, copy(edit), trusting), { code: "observation_missing" });
  // The oldest read decides the age, not the time at which the snapshot was put together.
  const old = copy((i) => void (i.cells[0].observedAt = new Date((NOW - 25 * 3600) * 1000).toISOString()));
  assert.throws(() => assessInventory(profile, references, names, old, trusting, expectFor(), NOW + 60), { code: "snapshot_stale" });
  // No provider ID gets through.
  const text = JSON.stringify(fromInventory(profile, references, names, inventory, rules));
  for (const secret of [A, Z, ...profile.resources.map((r) => r.id), "203.0.113.1"]) assert.ok(!text.includes(secret));
});

test("durations", () => {
  for (const [text, hours] of [["24h", 24], ["30m", 1], ["1h30m", 2], ["0s", 0], ["", null], [null, null], ["1d", null], ["99999h", null], ["-1h", null]] as const) assert.equal(hoursOf(text), hours, String(text));
});

test("a stored assessment counts only when the rules give it again from the same evidence", async () => {
  const { assessment: a, snapshot } = await run((c) => void (dns(c)[1]!["proxied"] = false));
  const expected = expectFor();
  assert.deepEqual(validate(profile, references, a, snapshot, expected), a);
  const [f] = a.findings as [Finding];
  const forged: [string, unknown, unknown?, unknown?][] = [
    ["a finding is left out", { ...a, findings: [] }], ["a finding is softened", { ...a, findings: [{ ...f, severity: "low" }] }], ["a finding is made up", { ...a, findings: [f, { ...f, id: "0".repeat(64) }] }],
    ["the evidence is another one", { ...a, findings: [{ ...f, evidence: [{ ...f.evidence[0]!, items_digest: "0".repeat(64) }] }] }], ["a pass is claimed", { ...a, judgments: a.judgments.map((j) => ({ ...j, state: "pass" })) }],
    ["it is dated later", { ...a, expires_at: "2027-01-01T00:00:00Z" }], ["another snapshot", a, { ...snapshot, taken_at: "2026-01-01T00:00:01Z" }], ["another policy", a, snapshot, { ...expected, version: 2 }], ["nothing", {}],
  ];
  for (const [name, stored, s = snapshot, e = expected] of forged) assert.throws(() => validate(profile, references, stored as Assessment, s, e), { code: "integrity_failed" }, name);
});

test("one mistake is one problem, and nothing is hidden behind another finding", async () => {
  const open = (c: FakeCloud): void => { dns(c)[0]!["proxied"] = false; dns(c)[1]!["proxied"] = false; };
  const more = (e: E): void => { e.waf_hosts = ["app.example.com"]; };
  const { assessment } = await run(open, more);
  const list = problems(assessment);
  assert.equal(list.flatMap((p) => [p.lead, ...p.also]).length, assessment.findings.length, "all findings are still there");
  const proxy = list.find((p) => p.cause.endsWith("app.example.com") && p.cause.startsWith("unproxied"))!;
  assert.deepEqual([proxy.lead, ...proxy.also].map((f) => f.rule).sort(), ["dns-exposure", "waf-reach"]);
  assert.equal(list.filter((p) => p.cause.startsWith("unproxied")).length, 2, "two records are two problems");
  const waf = list.find((p) => p.cause.startsWith("waf:"))!;
  assert.deepEqual([waf.lead.subject, waf.also.length], ["app.example.com#managed", 2], "the most severe one leads");
  assert.ok(list.every((p, i) => i === 0 || ["critical", "high", "medium", "low"].indexOf(list[i - 1]!.lead.severity) <= ["critical", "high", "medium", "low"].indexOf(p.lead.severity)));

  // Accepting one finding does not hide the other one of the same cause.
  const exception = (rule: string, subject: string) => ({ rule, ref: assessment.findings.find((f) => f.rule === rule && f.subject === subject)!.resource, subject, approved_by: "reviewer-one", reason: "moves next week", expires_at: "2026-01-10T00:00:00Z" });
  const half = problems((await run(open, (e) => { more(e); e.exceptions = [exception("dns-exposure", "app.example.com#CNAME")]; })).assessment).find((p) => p.id === proxy.id)!;
  assert.deepEqual([half.lead.rule, half.excepted], ["waf-reach", false]);
  const both = problems((await run(open, (e) => { more(e); e.exceptions = [exception("dns-exposure", "app.example.com#CNAME"), exception("waf-reach", "app.example.com")]; })).assessment);
  assert.deepEqual([both.find((p) => p.id === proxy.id)!.excepted, both.at(-1)!.excepted], [true, true]);
});

test("a finding that is only inferred is confirmed by a second look", async () => {
  const secret = (c: FakeCloud): void => void c.rows("workers.settings", A, id("worker-a")).push({ type: "plain_text", name: "API_KEY" });
  const allow = (e: E): void => void e.bindings[0]!.names.push("API_KEY");
  const first = (await run(secret, allow)).assessment;
  assert.equal(problems(first)[0]!.certainty, "once");
  clock.at += 60_000;
  const second = (await run(secret, allow)).assessment;
  clock.at -= 60_000;
  assert.equal(problems(second, first)[0]!.certainty, "confirmed");
  assert.throws(() => problems(first, first), { code: "profile_conflict" }, "the same look does not count twice");
  assert.equal(problems((await run((c) => void (dns(c)[1]!["proxied"] = false))).assessment)[0]!.certainty, "confirmed", "read directly");
});

test("a node without a part that the rules need is counted as left out, and never dropped in silence", async () => {
  const cloud = good();
  ruleset(CUSTOM, [{ action: "block" }])(cloud);
  const inventory = await read(cloud);
  const trusting = { ...rules, verifySnapshot: (v: unknown) => v as Inventory };
  const omitted = (edit: (i: any) => void): string[] => { const c = structuredClone(inventory); edit(c); return fromInventory(profile, references, names, c, trusting).source.omitted.map((o) => `${o.section} ${o.why} ${o.count}`); };
  const node = (i: any, type: string) => i.nodes.find((n: any) => n.attrs.policy_type === type || n.kind === type);
  assert.deepEqual(omitted(() => undefined), []);
  const cases: [string, (i: any) => void, string][] = [
    ["a record without a type", (i) => void delete node(i, "dns_record").attrs.type, "dns not_representable 1"],
    ["a ruleset without a phase", (i) => void delete node(i, "ruleset").attrs.phase, "waf not_representable 1"],
    ["a policy without a decision", (i) => void delete node(i, "access_policy").attrs.decision, "access not_representable 1"],
    ["a policy that lets in nobody that is named", (i) => void (node(i, "access_policy").attrs.selectors = ["require:auth_method"]), "access not_representable 1"],
    ["a policy without its place", (i) => i.edges.forEach((e: any) => { if (e.kind === "executes") delete e.attrs.precedence; }), "access not_representable 1"],
    ["an operation without a method", (i) => void delete node(i, "api_operation").attrs.method, "api_shield not_representable 1"],
    ["an operation with a method of its own", (i) => void (node(i, "api_operation").attrs.method = "other"), "api_shield not_representable 1"],
    ["an operation without a path", (i) => void delete node(i, "api_operation").attrs.endpoint, "api_shield not_representable 1"],
    ["an operation with a hidden path", (i) => void (node(i, "api_operation").attrs.endpoint = "/v1/{masked}"), "api_shield not_representable 1"],
  ];
  for (const [name, edit, line] of cases) assert.deepEqual(omitted(edit), [line], name);
});

test("what a WAF rule does beyond its action is read, and what is not understood counts as the worst that it may be", async () => {
  const cloud = good();
  ruleset(CUSTOM, [{ action: "skip" }, { action: "block" }, { action: "execute" }])(cloud);
  const inventory = await read(cloud);
  const trusting = { ...rules, verifySnapshot: (v: unknown) => v as Inventory };
  const waf = (effects?: string[]) => {
    const c: any = structuredClone(inventory);
    const node = c.nodes.find((n: any) => n.attrs.policy_type === "ruleset");
    if (effects) node.attrs.effects = effects;
    else delete node.attrs.effects;
    return fromInventory(profile, references, names, c, trusting).snapshot.sections.waf.items.map((r) => [r.skips.join(), r.log_only]);
  };
  const all = "managed,ratelimit,remaining";
  const cases: [string, string[] | undefined, string, boolean | null][] = [
    ["one phase", ["skips:http_ratelimit", "none", "acts"], "ratelimit", false],
    ["two phases and the rest", ["skips:current,http_ratelimit,http_request_firewall_managed", "none", "logs_only"], all, true],
    ["the rest of its own ruleset", ["skips:current", "none", "unknown"], "remaining", null],
    ["a phase that the rules do not know", ["skips:http_ratelimit,http_request_sbfm", "none", "acts"], all, false],
    ["an unknown skip", ["unknown", "none", "toString"], all, null],
    ["no effects", undefined, all, null],
    ["effects of another version of the rules", ["skips:http_ratelimit", "acts"], all, null],
  ];
  for (const [name, effects, skips, logs] of cases) assert.deepEqual(waf(effects), [[skips, false], ["", false], ["", logs]], name);
});

test("an application that also guards something that cannot be shown makes no false alarm about it", async () => {
  const { assessment, source, snapshot } = await run((c) => void (app(c)["self_hosted_domains"] = ["admin.example.com", "*.internal.example.com"]), (e) => void e.access_hosts.push("x.internal.example.com"));
  assert.deepEqual(found(assessment), []);
  assert.equal(state(assessment, "access-policy"), "not_assessed");
  assert.deepEqual([snapshot.sections.access.coverage, snapshot.sections.access.items.length, source.omitted.map((o) => `${o.section} ${o.count}`)], ["partial", 1, ["access 1"]]);
  // Without any host nobody can say what it guards.
  const none = await run((c) => { const a = app(c); a["self_hosted_domains"] = []; delete a["domain"]; });
  assert.deepEqual([none.snapshot.sections.access.coverage, none.snapshot.sections.access.items.length, none.source.omitted.map((o) => `${o.section} ${o.count}`)], ["partial", 0, ["access 1"]]);
});

test("evidence that nobody could give is named, with what it may hide and where the provider has it", async () => {
  const one = await run();
  assert.deepEqual(one.assessment.findings, []);
  const missing = unavailable(one.snapshot, one.source);
  assert.deepEqual(conclusion(one.assessment, missing), { state: "not_established", may_hide: "critical" }, "no finding is not the same as no problem");
  const named = missing.map((m) => `${m.may_hide} ${m.section}.${m.evidence} ${m.why} ${m.source?.state ?? "-"}`);
  for (const line of ["critical tls.certificate_days unknown_value not_registered", "critical tls.dns_only_enforced unknown_value not_registered", "low tls.hsts unknown_value not_read", "critical tokens.* coverage not_registered", "critical dependencies.* coverage own_files", "medium access.policies.require_mfa unknown_value withheld", "high api_shield.* coverage -"]) assert.ok(named.includes(line), `${line} in ${named.join("; ")}`);
  assert.deepEqual(missing.map((m) => m.may_hide), missing.map((m) => m.may_hide).toSorted((a, b) => ["critical", "high", "medium", "low"].indexOf(a) - ["critical", "high", "medium", "low"].indexOf(b)));

  // Every value that a rule could not judge is behind an entry of the list. No gap is silent.
  const cases: ((c: FakeCloud) => void)[] = [
    (c) => void c.list("r2.list", A, [{ name: id("r2-a"), jurisdiction: "eu" }]),
    ruleset(CUSTOM, [{ action: "skip" }, { action: "block" }, { action: "execute" }]),
    (c) => void (dns(c)[1]!["proxied"] = null),
    (c) => void (c.fault = (r) => (r.operation === "access.policies" ? fail("denied") : r.operation === "dns.list" ? fail("unsupported") : undefined)),
    (c) => void dns(c).push({ id: "rec-5", type: "HTTPS", name: "x.example.com", content: "x", proxied: false }),
  ];
  for (const [i, edit] of cases.entries()) {
    const { snapshot, source, assessment } = await run(edit, (e) => void (e.waf_hosts = ["app.example.com"]));
    const list = unavailable(snapshot, source);
    const covered = new Set(list.flatMap((m) => m.rules));
    for (const j of assessment.judgments.filter((x) => x.state === "not_assessed")) assert.ok(covered.has(j.rule), `case ${i}: ${j.rule} is not assessed and nobody says why`);
    for (const m of list.filter((x) => ["dev_url", "cors"].includes(x.evidence))) assert.equal(m.count, 1, "only the bucket is asked, not the database");
    if (i === 0) assert.ok(list.some((m) => m.evidence === "dev_url" && m.may_hide === "critical"));
    if (i === 3) assert.ok(list.some((m) => m.section === "access" && m.why === "coverage"));
    if (i === 4) assert.ok(list.some((m) => m.section === "dns" && m.why === "left_out" && m.count === 1));
  }
});

test("the list of missing reads follows the connector's own registry", () => {
  const { operations } = JSON.parse(readFileSync(new URL("../../registry/operations/snapshot.v1.json", import.meta.url), "utf8")) as { operations: { method: string; path: string }[] };
  const paths = new Set(operations.filter((o) => o.method === "GET").map((o) => o.path));
  for (const [section, values] of Object.entries(VALUES)) for (const [name, e] of Object.entries(values as Record<string, { source: { state: string; at: string } | null } | null>)) {
    if (e?.source) assert.equal(paths.has(e.source.at), e.source.state !== "not_registered", `${section}.${name}: ${e.source.at}`);
  }
});

test("changing the judgment label cannot promote incomplete inventory to clean", async () => {
  const { assessment } = await run();
  const all = (state: Assessment["judgments"][number]["state"]): Assessment => ({ ...assessment, judgments: assessment.judgments.map((j) => ({ ...j, state })) });
  assert.equal(conclusion(all("pass"), []).state, "not_established");
  assert.equal(conclusion(all("excepted"), []).state, "not_established");
  assert.equal(conclusion(all("not_assessed"), []).state, "not_established");
  const bad = (await run((c) => void (policy(c)["require"] = []))).assessment;
  assert.equal(conclusion(bad, []).state, "findings");
});

test("every jurisdiction that the inventory knows has a place in the rules", async () => {
  const inventory = await read(good());
  const trusting = { ...rules, verifySnapshot: (v: unknown) => v as Inventory };
  const region = (jurisdiction: string): unknown => {
    const c: any = structuredClone(inventory);
    c.nodes.find((n: any) => n.kind === "d1_database").attrs.jurisdiction = jurisdiction;
    return fromInventory(profile, references, names, c, trusting).snapshot.sections.storage.items[0]!.jurisdiction;
  };
  assert.deepEqual([...JURISDICTIONS, "moon"].map(region), ["none", "eu", "us", "fedramp", "fedramp", null]);
});

test("values that a later reader adds are used, and one that is unclear stays open", async () => {
  const cloud = good();
  cloud.list("r2.list", A, [{ name: id("r2-a") }]);
  ruleset(CUSTOM, [{ id: "r1", action: "block", enabled: true }])(cloud);
  const inventory = await read(cloud);
  // The fields of Session C's next reader, written into a finished inventory. So these tests need no particular version of it.
  const later = (edit: (node: (kind: string, label?: string) => any, all: any) => void) => {
    const c: any = structuredClone(inventory);
    edit((kind, label) => c.nodes.find((n: any) => n.kind === kind && (label === undefined || n.label === label)), c);
    return fromInventory(profile, references, names, c, { ...rules, verifySnapshot: (v: unknown) => v as Inventory });
  };
  const value = (kind: string, field: string, given: unknown, show: (s: ReturnType<typeof later>["snapshot"]["sections"]) => unknown): unknown =>
    show(later((node) => void (given === undefined ? delete node(kind).attrs[field] : (node(kind).attrs[field] = given))).snapshot.sections);

  const hsts = (given: unknown) => value("zone", "hsts", given, (s) => s.tls.items[0]!.hsts);
  assert.deepEqual([["enabled", "max_age=60", "preload"], ["disabled"], ["enabled", "max_age=0"], ["enabled"], ["enabled", "max_age=soon"], [], undefined].map(hsts), [true, false, false, null, null, null, null]);

  const ref = refs["worker-a"];
  const worker = (field: string) => (given: unknown) => value("worker", field, given, (s) => (s.workers.items.find((w) => w.ref === ref) as any)[field]);
  for (const field of ["preview_urls", "workers_dev"]) {
    const on = later((_, c) => c.nodes.filter((n: any) => n.kind === "worker").forEach((n: any) => (n.attrs[field] = true))).snapshot.sections.workers.items;
    assert.deepEqual(on.map((w: any) => w[field]), [true, true], field);
    assert.equal(worker(field)(undefined), null, field);
  }

  const bucket = (s: ReturnType<typeof later>["snapshot"]["sections"]) => s.storage.items.find((i) => i.kind === "r2")!;
  assert.deepEqual([true, false, "no", undefined].map((v) => value("r2_bucket", "public_address", v, (s) => bucket(s).dev_url)), [true, false, null, null]);
  const cors = (given: unknown) => value("r2_bucket", "cors", given, (s) => bucket(s).cors);
  assert.deepEqual([[], ["listed: GET"], ["listed: GET", "any: GET PUT"], ["pattern: GET"], ["pattern: GET", "any: GET"], ["listed: GET", "new: GET"], undefined].map(cors), ["none", "listed", "any", null, "any", null, null]);

  const rule = (scopes: unknown) => later((_, c) => void (c.nodes.find((n: any) => n.attrs.policy_type === "ruleset").attrs.scopes = scopes)).snapshot.sections.waf.items[0]!.hosts;
  assert.deepEqual([["all"], ["hosts:b.example.com,a.example.com"], ["within:a.example.com"], ["unlisted"], ["unknown"], ["hosts:"], ["all", "all"], undefined].map(rule), [[], ["a.example.com", "b.example.com"], null, null, null, null, null, null]);
  assert.equal(rule([`hosts:${Array.from({ length: 201 }, (_, i) => `h${i}.example.com`).join(",")}`]), null, "too many to show");

  // Domains of a bucket count only when all of them have a name here. The number includes zones that nobody granted.
  const domains = (count: unknown, hosts: readonly string[], enabled = true) => {
    const made = later((node, c) => {
      const [zone, r2] = [node("zone"), node("r2_bucket")];
      if (count !== undefined) r2.attrs.public_domains = count;
      for (const host of hosts) {
        c.nodes.push({ ...zone, ref: `x-${host}`, kind: "domain", label: host, attrs: { hostname: host, source: "r2", enabled } });
        c.edges.push({ from: `x-${host}`, kind: "hosts", to: r2.ref, attrs: {}, provenance: zone.provenance });
      }
    });
    return [bucket(made.snapshot.sections).custom_domains, made.source.omitted.filter((o) => o.section === "storage").length];
  };
  assert.deepEqual(domains(0, []), [[], 0]);
  assert.deepEqual(domains(2, ["Files.example.com", "cdn.example.com"]), [["cdn.example.com", "files.example.com"], 0]);
  assert.deepEqual(domains(2, ["files.example.com"]), [null, 1], "one name is in a zone that nobody granted");
  assert.deepEqual(domains(0, ["files.example.com"], false), [[], 0], "a domain that is off shows nothing");
  assert.deepEqual(domains(undefined, ["files.example.com"]), [null, 0]);
  const many = Array.from({ length: 51 }, (_, i) => `h${i}.example.com`);
  assert.deepEqual(domains(51, many), [null, 1], "too many to show is not none");

  const record = (edit: (from: string, c: any) => void) => {
    const made = later((node, c) => edit(node("dns_record", "app.example.com").ref, c));
    return made.snapshot.sections.dns.items.find((r) => r.name === "app.example.com")!.target;
  };
  assert.equal(record(() => {}), "unknown");
  for (const [status, shown] of [["missing", "missing"], ["unknown", "unknown"], ["hidden", "unknown"], ["ambiguous", "unknown"]]) assert.equal(record((from, c) => { c.unresolved = [{ from, edge: "points_to", targetKind: "dns_record", status }]; }), shown);
  assert.equal(record((from, c) => { c.unresolved = [{ from, edge: "resolved_by", targetKind: "worker", status: "missing" }]; }), "unknown", "another link that is missing says nothing about the target");
  assert.equal(record((from, c) => { c.unresolved = []; c.edges.push({ from, kind: "points_to", to: c.nodes.find((n: any) => n.kind === "dns_record" && n.ref !== from).ref, attrs: {}, provenance: c.nodes[0].provenance }); }), "owned");
});

test("an account or zone with the same inventory alias cannot be substituted", async () => {
  const inventory = await read(good());
  for (const other of [
    profileOf("demo-gefi", "dev", (p) => { p.account.id = "9".repeat(32); }),
    profileOf("demo-gefi", "dev", (p) => { p.zones = [{ alias: "zone-a", id: "9".repeat(32) }]; }),
  ]) {
    assert.throws(() => fromInventory(other, references, names, inventory, rules), { code: "profile_conflict" });
  }
});

test("conflicting inventory rows leave the affected TLS setting unassessed in either order", async () => {
  const inventory = await read(good());
  const trusting = { ...rules, verifySnapshot: (v: unknown) => v as Inventory };
  for (const values of [["strict", "flexible"], ["flexible", "strict"]]) {
    const changed = {
      ...inventory,
      nodes: inventory.nodes.map((node) => node.kind === "zone" ? {
        ...node, attrs: { ...node.attrs, tls_settings: values.map((value) => `ssl=${value}`) },
      } : node),
    };
    const { assessment, snapshot } = assessInventory(profile, references, names, changed, trusting, expectFor(), NOW);
    assert.equal(snapshot.sections.tls.items[0]!.mode, null);
    assert.equal(state(assessment, "tls-policy"), "not_assessed");
    assert.equal(conclusion(assessment, unavailable(snapshot)).state, "not_established");
  }
});

test("an unresolved WAF skip never proves either protection or a missing control", async () => {
  const unknownSkip = ruleset("http_request_firewall_custom", [
    { id: "skip-one", action: "skip", enabled: true, expression: "true" },
    { id: "block-one", action: "block", enabled: true, expression: "true" },
  ]);
  const { assessment } = await run(unknownSkip, (e) => { e.waf_hosts = ["app.example.com"]; e.waf_phases = ["custom"]; });
  assert.equal(state(assessment, "waf-coverage"), "not_assessed");
  assert.ok(!found(assessment).includes("waf-coverage app.example.com#custom"));
});
