/** Ways in from the internet: preview addresses, public buckets, HSTS, the reach of firewall rules, DNS targets. Invented data. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { compareSnapshots } from "../../inventory/drift.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { dependentsOf } from "../../inventory/impact.ts";
import { pictureOf } from "../../inventory/infrastructure.ts";
import { PROPOSED_OPERATIONS } from "../../inventory/operations.ts";
import type { ProviderRequest, ProviderResponse } from "../../inventory/ports.ts";
import { coverageReport } from "../../inventory/report.ts";
import type { Scope } from "../../inventory/scope.ts";
import { reachOf, reachText } from "../../edge/read/expression.ts";
import { PROPOSALS } from "../../registry/proposals.ts";
import { ACCOUNT_A, CANARY, demoCloud, drawing, fail, type FakeCloud, find, fixedClock, fullApprovals, ok, scan, scopeA, ZONE_A } from "./cloud.ts";

const ALL = Object.keys(PROPOSED_OPERATIONS);
const scope = (confirmed: readonly string[] = ALL): Scope => scopeA({ approvals: { ...fullApprovals, confirmedOperations: [...(fullApprovals.confirmedOperations ?? []), ...confirmed] } });
function cloudWith(change: (cloud: FakeCloud) => void = () => undefined): FakeCloud {
  const cloud = demoCloud()
    .item("workers.subdomain", ACCOUNT_A, { enabled: false, previews_enabled: true }, "worker-a")
    .item("r2.managed_domain", ACCOUNT_A, { bucketId: CANARY, domain: `pub-${CANARY}.r2.dev`, enabled: false }, "bucket-a")
    .item("r2.cors", ACCOUNT_A, { rules: [{ allowed: { methods: ["PUT", "GET"], origins: [`https://${CANARY}.example`] } }, { allowed: { methods: ["GET"], origins: ["*"] } }] }, "bucket-a")
    .list("r2.custom_domains", ACCOUNT_A, [
      { domain: "files.demo.example", enabled: true, zoneId: ZONE_A, minTLS: "1.2", status: { ownership: "active", ssl: "active" } },
      { domain: `${CANARY}.example`, enabled: true, zoneId: "f".repeat(32), status: {} },
    ], "bucket-a");
  change(cloud);
  return cloud;
}
const failing = (operation: string, code: Parameters<typeof fail>[0] = "denied") => (request: ProviderRequest): ProviderResponse | undefined => (request.operation === operation ? fail(code) : undefined);

test("the proposed reads are those that Session A recorded, and none is asked for without a confirmation", async () => {
  const paths = Object.values(PROPOSED_OPERATIONS).map((row) => row.path.replace(/^A/u, "/accounts/{account_id}")).sort();
  assert.deepEqual(paths, PROPOSALS.map((row) => row.path).sort());
  const cloud = cloudWith();
  const { snapshot } = await scan({ cloud, scope: scope([]) });
  assert.ok(!cloud.calls.some((call) => ALL.includes(call.operation)));
  // One gap for the account and operation, however many resources there are.
  for (const id of ["workers.subdomain", "r2.cors"]) assert.equal(snapshot.gaps.filter((gap) => gap.operation === id && gap.code === "permission_unconfirmed").length, 1);
  assert.equal(find(snapshot, "worker").attrs["preview_urls"], undefined);
});

test("confirmed reads show the ways in, without addresses, sites or names of other zones", async () => {
  const { snapshot } = await scan({ cloud: cloudWith(), scope: scope() });
  const { workers_dev, preview_urls } = find(snapshot, "worker").attrs;
  assert.deepEqual({ workers_dev, preview_urls }, { workers_dev: false, preview_urls: true });
  const { public_address, public_domains, cors } = find(snapshot, "r2_bucket").attrs;
  assert.deepEqual({ public_address, public_domains, cors }, { public_address: false, public_domains: 2, cors: ["listed: GET PUT", "any: GET"] });
  assert.ok(drawing(snapshot).includes("domain:files.demo.example -hosts-> r2_bucket:bucket-a"));
  assert.ok(!JSON.stringify(snapshot).includes(CANARY));
  const graph = new ResourceGraph(snapshot);
  const picture = pictureOf(graph, find(snapshot, "r2_bucket"));
  assert.deepEqual(picture.entrances.map((item) => item.resource.label), ["files.demo.example"]);
  assert.deepEqual(picture.open.entrances, ["custom domains: not all shown"]);
  assert.equal(picture.open.exposure, undefined);
});

test("a read that failed or was never made is no private bucket and no change", async () => {
  const [seen] = [await scan({ cloud: cloudWith(), scope: scope() })];
  const denied = cloudWith((cloud) => { cloud.fault = failing("r2.managed_domain"); });
  for (const [cloud, confirmed] of [[denied, ALL], [cloudWith(), []]] as const) {
    const { snapshot } = await scan({ cloud, scope: scope(confirmed), clock: fixedClock(Date.parse("2026-01-02T00:00:00Z")) });
    const drift = compareSnapshots(seen.snapshot, snapshot);
    assert.deepEqual(drift.changed, []);
    assert.deepEqual(drift.removed, []);
    assert.ok(drift.unverified.some((item) => item.fields.includes("public_address")));
    assert.equal(drift.conclusive, false);
    // The other way round, the first finished read is no change either.
    assert.deepEqual(compareSnapshots(snapshot, seen.snapshot).changed, []);
    const picture = pictureOf(new ResourceGraph(snapshot), find(snapshot, "r2_bucket"));
    assert.equal(picture.exposure["public_address"], null);
    assert.ok(picture.open.exposure?.includes("public_address: not read"));
    const row = coverageReport(snapshot).products.find((item) => item.product === "R2 public addresses");
    assert.equal(row?.state, "partial");
  }
});

test("what depends on a bucket or a project is never called complete while its names are unread", async () => {
  const missing = async (confirmed: readonly string[], kind: "r2_bucket" | "pages_project" | "dns_record", label: string, cloud = cloudWith()) => {
    const { snapshot } = await scan({ cloud, scope: scope(confirmed) });
    return dependentsOf(new ResourceGraph(snapshot), find(snapshot, kind, label).ref).missingEvidence.map((item) => `${item.kind} ${item.reason} ${item.operation}`);
  };
  const unread = "domain permission_unconfirmed r2.custom_domains";
  assert.ok((await missing([], "r2_bucket", "bucket-a")).includes(unread));
  assert.ok(!(await missing([], "pages_project", "site-a")).includes(unread), "the names of buckets say nothing about a project");
  assert.ok(!(await missing(ALL, "r2_bucket", "bucket-a")).some((item) => item.startsWith("domain")));
  const noRecords = cloudWith((cloud) => { cloud.fault = failing("dns.list"); });
  assert.ok((await missing(ALL, "pages_project", "site-a", noRecords)).includes("dns_record denied dns.list"));
});

test("a bucket that becomes public is a change", async () => {
  const before = await scan({ cloud: cloudWith(), scope: scope() });
  const after = await scan({ cloud: cloudWith((cloud) => cloud.item("r2.managed_domain", ACCOUNT_A, { bucketId: "b", domain: "d", enabled: true }, "bucket-a")), scope: scope() });
  assert.deepEqual(compareSnapshots(before.snapshot, after.snapshot).changed.map((item) => item.fields), [[{ field: "public_address", before: false, after: true }]]);
});

test("answers of another form leave the value open", async () => {
  const broken: readonly (readonly [string, unknown, string, string])[] = [
    ["workers.subdomain", { enabled: false }, "worker", "preview_urls"],
    ["workers.subdomain", { enabled: false, previews_enabled: "no" }, "worker", "workers_dev"],
    ["r2.managed_domain", {}, "r2_bucket", "public_address"],
    ["r2.managed_domain", [], "r2_bucket", "public_address"],
    ["r2.cors", {}, "r2_bucket", "cors"],
    ["r2.cors", { rules: [{ allowed: { origins: ["*"] } }] }, "r2_bucket", "cors"],
    ["r2.cors", { rules: [{ allowed: { origins: [7], methods: ["GET"] } }] }, "r2_bucket", "cors"],
    ["r2.cors", { rules: [{ allowed: { origins: ["*"], methods: ["TRACE"] } }] }, "r2_bucket", "cors"],
  ];
  for (const [id, answer, kind, field] of broken) {
    const { snapshot } = await scan({ cloud: cloudWith((cloud) => { cloud.fault = (request) => (request.operation === id ? ok(answer) : undefined); }), scope: scope() });
    assert.equal(find(snapshot, kind as "worker").attrs[field], undefined, `${id} ${JSON.stringify(answer)}`);
    assert.ok(snapshot.gaps.some((gap) => gap.operation === id && gap.code === "malformed"), id);
  }
  const { snapshot } = await scan({ cloud: cloudWith((cloud) => cloud.item("r2.cors", ACCOUNT_A, { rules: [] }, "bucket-a")), scope: scope() });
  assert.deepEqual(find(snapshot, "r2_bucket").attrs["cors"], [], "no rules is an answer");
});

test("an incomplete list of names never says how many there are, and removes none", async () => {
  const before = await scan({ cloud: cloudWith(), scope: scope() });
  for (const answer of [ok({ domains: [{ domain: "files.demo.example", enabled: true, zoneId: ZONE_A }, { domain: "x.demo.example" }] }), ok({ domains: "none" }), fail("rate_limited"), ok({ domains: [] }, { totalPages: 3 })]) {
    const { snapshot } = await scan({ cloud: cloudWith((cloud) => { cloud.fault = (request) => (request.operation === "r2.custom_domains" ? answer : undefined); }), scope: scope() });
    assert.equal(find(snapshot, "r2_bucket").attrs["public_domains"], undefined);
    assert.deepEqual(compareSnapshots(before.snapshot, snapshot).removed, []);
  }
  const gone = await scan({ cloud: cloudWith((cloud) => cloud.list("r2.custom_domains", ACCOUNT_A, [], "bucket-a")), scope: scope() });
  assert.deepEqual(compareSnapshots(before.snapshot, gone.snapshot).removed.map((item) => item.label), ["files.demo.example"]);
});

test("a bucket in a jurisdiction is not asked about, because the answer could be about another one", async () => {
  const cloud = cloudWith((each) => each.list("r2.list", ACCOUNT_A, [{ name: "bucket-a", jurisdiction: "eu" }]));
  const { snapshot } = await scan({ cloud, scope: scope() });
  assert.ok(!cloud.calls.some((call) => call.operation.startsWith("r2.c") || call.operation === "r2.managed_domain"));
  assert.equal(snapshot.gaps.filter((gap) => gap.code === "unsupported" && gap.kind === "r2_bucket").length, 3);
});

test("HSTS is read on its own, and a refusal leaves the TLS settings alone", async () => {
  const header = (value: unknown) => scan({ cloud: cloudWith((cloud) => cloud.item("zone_settings.get", ZONE_A, { id: "security_header", value }, "security_header")) });
  const hsts = async (value: unknown) => find((await header(value)).snapshot, "zone").attrs["hsts"];
  assert.deepEqual(await hsts({ strict_transport_security: { enabled: true, max_age: 60, preload: true } }), ["enabled", "max_age=60", "preload"]);
  assert.deepEqual(await hsts({ strict_transport_security: { enabled: false, max_age: 60 } }), ["disabled"]);
  for (const odd of [null, {}, { strict_transport_security: { enabled: true } }, { strict_transport_security: { enabled: "on", max_age: 1 } }]) assert.equal(await hsts(odd), undefined);
  const quiet = cloudWith();
  assert.equal(find((await scan({ cloud: quiet, hsts: false })).snapshot, "zone").attrs["hsts"], undefined);
  assert.ok(!quiet.calls.some((call) => call.path["setting_id"] === "security_header"));
  const { snapshot } = await scan({ cloud: cloudWith((cloud) => { cloud.fault = (request) => (request.path["setting_id"] === "security_header" ? fail("denied") : undefined); }) });
  assert.equal(find(snapshot, "zone").attrs["hsts"], undefined);
  assert.ok(Array.isArray(find(snapshot, "zone").attrs["tls_settings"]));
});

test("the reach of a rule is told only when the whole expression is understood", () => {
  const reach = (text: string | null): string => reachText(reachOf(text), (host) => host !== "secret.demo.example");
  for (const [text, expected] of [
    ["true", "all"],
    ["(true)", "all"],
    ['http.host eq "a.demo.example"', "hosts:a.demo.example"],
    ['(http.host in {"b.demo.example" "a.demo.example"})', "hosts:a.demo.example,b.demo.example"],
    ['http.host eq "a.demo.example" or (http.host == "b.demo.example")', "hosts:a.demo.example,b.demo.example"],
    ['http.host eq "a.demo.example" and http.request.uri.path contains " or true"', "within:a.demo.example"],
    ['(http.host eq "a.demo.example" && ip.src in {203.0.113.0/24}) || http.host eq "b.demo.example"', "within:a.demo.example,b.demo.example"],
    ['http.host eq "a.demo.example" and true', "hosts:a.demo.example"],
    ['http.host eq "a.demo.example" or ip.src eq 203.0.113.9', "unknown"],
    ['not http.host eq "a.demo.example"', "unknown"],
    ['http.host ne "a.demo.example"', "unknown"],
    ['http.host eq "a.demo.example" and http.host eq "b.demo.example"', "unknown"],
    ['http.host eq "a.demo.example" xor true', "unknown"],
    ['http.host eq "A.demo.example"', "unknown"],
    ['http.host eq "a.demo.example', "unknown"],
    ['(http.host eq "a.demo.example"', "unknown"],
    ['http.host eq "a.demo.example\\"" and true', "unknown"],
    ['http.host eq r#"a.demo.example"#', "unknown"],
    ['http.host eq "secret.demo.example"', "unlisted"],
    [`http.host in {${Array.from({ length: 30 }, (_, n) => `"host-${n}.demo.example"`).join(" ")}}`, "unknown"],
    ["(".repeat(40) + "true" + ")".repeat(40), "all"],
    ["", "unknown"], [null, "unknown"],
  ] as const) assert.equal(reach(text), expected, String(text));
});

test("a ruleset names only hosts that the inventory shows", async () => {
  const rule = (id: string, expression: string) => ({ id, action: "block", enabled: true, version: "1", expression });
  const { snapshot } = await scan({ cloud: cloudWith((cloud) => cloud.item("rulesets.zone_get", ZONE_A, { id: "rs-zone", version: "3", rules: [
    rule("r1", 'http.host eq "app.demo.example"'), rule("r2", 'http.host eq "www.demo.example" and http.request.uri.path eq "/admin"'), rule("r3", `http.host eq "${CANARY.toLowerCase()}.example"`), rule("r4", "true"),
  ] }, "rs-zone")) });
  const policy = snapshot.nodes.find((node) => node.attrs["ruleset_kind"] === "zone");
  assert.deepEqual(policy?.attrs["scopes"], ["hosts:app.demo.example", "within:www.demo.example", "unlisted", "all"]);
  assert.ok(!JSON.stringify(snapshot).toLowerCase().includes(CANARY.toLowerCase()));
});

const record = (id: string, name: string, content: string, type = "CNAME") => ({ id, type, name, content, proxied: true, ttl: 1 });
const withRecords = (...records: readonly ReturnType<typeof record>[]) => cloudWith((cloud) => void cloud.rows("dns.list", ZONE_A).push(...records));
const targetOf = (snapshot: Awaited<ReturnType<typeof scan>>["snapshot"], name: string): readonly string[] => {
  const { ref } = find(snapshot, "dns_record", name);
  const names = new Map(snapshot.nodes.map((node) => [node.ref, `${node.kind}:${node.label}`]));
  return [...snapshot.edges.filter((edge) => edge.from === ref && edge.kind === "points_to").map((edge) => names.get(edge.to) as string), ...snapshot.unresolved.filter((item) => item.from === ref && item.edge === "points_to").map((item) => item.status)];
};

test("a CNAME is joined to its target, and only a name in a granted zone can be missing", async () => {
  const cloud = withRecords(
    record("c1", "alias.demo.example", "ORIGIN.demo.example."), record("c2", "preview.demo.example", "feature-x.site-a.pages.dev"), record("c3", "foreign.demo.example", "somebody.pages.dev"),
    record("c4", "gone.demo.example", "deleted.demo.example"), record("c5", "out.demo.example", "elsewhere.example"), record("c6", "deep.demo.example", "x.lab.demo.example"),
    record("c7", "self.demo.example", "self.demo.example"), record("c8", "near.demo.example", "x.notdemo.example"),
  );
  const { snapshot } = await scan({ cloud });
  assert.deepEqual(targetOf(snapshot, "www.demo.example"), ["pages_project:site-a"]);
  assert.deepEqual(targetOf(snapshot, "alias.demo.example"), ["dns_record:origin.demo.example"]);
  assert.deepEqual(targetOf(snapshot, "preview.demo.example"), ["pages_project:site-a"]);
  assert.deepEqual(targetOf(snapshot, "foreign.demo.example"), ["unknown"]);
  assert.deepEqual(targetOf(snapshot, "gone.demo.example"), ["missing"]);
  assert.deepEqual(targetOf(snapshot, "out.demo.example"), []);
  assert.deepEqual(targetOf(snapshot, "deep.demo.example"), ["unknown"], "a delegated part is read elsewhere");
  assert.deepEqual(targetOf(snapshot, "self.demo.example"), []);
  assert.ok(snapshot.gaps.some((gap) => gap.subject === find(snapshot, "dns_record", "self.demo.example").ref && gap.code === "unresolved_reference"));
  assert.deepEqual(targetOf(snapshot, "near.demo.example"), []);
  assert.ok(!JSON.stringify(snapshot).includes("deleted.demo.example"), "the name of the target is not told");
  const site = find(snapshot, "pages_project");
  const dependents = new ResourceGraph(snapshot).dependents(site.ref).visits.map((visit) => visit.node.label);
  assert.ok(dependents.includes("www.demo.example") && dependents.includes("preview.demo.example"));
});

test("a target is not missing while records are unread or a wildcard answers for it", async () => {
  const gone = record("c4", "gone.demo.example", "deleted.demo.example");
  const wild = await scan({ cloud: withRecords(gone, record("w", "*.demo.example", "192.0.2.1", "A")) });
  assert.deepEqual(targetOf(wild.snapshot, "gone.demo.example"), ["unknown"]);
  const cloud = withRecords(gone);
  cloud.pageSize = 3;
  cloud.fault = (request) => (request.operation === "dns.list" && request.query["page"] === 2 ? fail("rate_limited") : undefined);
  const cut = await scan({ cloud });
  assert.ok(cloud.calls.some((call) => call.operation === "dns.list" && call.query["page"] === 2));
  assert.ok(cut.snapshot.unresolved.filter((item) => item.edge === "points_to").every((item) => item.status === "unknown"));
});

test("a renamed environment is a change of the grant, for the new relations too", async () => {
  const before = await scan({ cloud: cloudWith(), scope: scope() });
  const moved = { ...scope(), accounts: scope().accounts.map((account) => ({ ...account, env: "staging" })) };
  const after = await scan({ cloud: cloudWith(), scope: moved });
  const drift = compareSnapshots(before.snapshot, after.snapshot);
  assert.deepEqual([drift.added, drift.removed], [[], []]);
  assert.ok(drift.unknown.length > 0 && drift.unknown.filter((item) => item.kind !== "placement").every((item) => item.reason === "scope_changed"));
  assert.ok(!drift.edges.some((edge) => edge.change === "removed" || edge.change === "added"));
});
