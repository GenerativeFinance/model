/** #69: DNS, TLS, rulesets, Access, Gateway, API Shield. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { sha256 } from "../../inventory/canonical.ts";
import { templateOf } from "../../edge/read/access.ts";
import { classifyContent, effectivePolicy } from "../../edge/read/index.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import type { Snapshot } from "../../inventory/snapshot.ts";
import { ACCOUNT_A, CANARY, demoCloud, denyWhen, fail, find, fullApprovals, scan, scopeA, ZONE_A } from "./cloud.ts";

const policyOf = (snapshot: Snapshot): ReturnType<typeof effectivePolicy> => effectivePolicy(new ResourceGraph(snapshot), find(snapshot, "zone").ref);

test("DNS records show class and a keyed digest, never content", async () => {
  const { snapshot } = await scan();
  const text = JSON.stringify(snapshot);
  for (const secret of [CANARY, "10.1.2.3", "ns1.elsewhere.example"]) assert.ok(!text.includes(secret));
  assert.equal(find(snapshot, "dns_record", "lab.demo.example").attrs["delegation"], "delegated_subdomain");
  assert.equal(find(snapshot, "dns_record", "origin.demo.example").attrs["content_class"], "private_address");
  // A plain hash of an address could be reversed by trying all addresses.
  assert.ok(!text.includes(sha256("10.1.2.3").slice(0, 16)));
});

test("record contents are classified without echoing them", () => {
  for (const [type, content, expected] of [["TXT", '"v=spf1 -all"', "spf"], ["TXT", "v=DMARC1; p=none", "dmarc"], ["TXT", "k=rsa; p=abc", "dkim"], ["TXT", "anything", "opaque_text"], ["A", "192.0.2.1", "placeholder_address"], ["AAAA", "fd00::1", "private_address"], ["CNAME", "X.Pages.Dev.", "pages_dev"], ["CNAME", "id.cfargotunnel.com", "tunnel"], ["MX", "mail", "other"]] as const) {
    assert.equal(classifyContent(type, content), expected);
  }
});

test("effective policy lists account rules before zone rules in the documented phase order", async () => {
  const cloud = demoCloud();
  cloud.rows("rulesets.zone_list", ZONE_A).push({ id: "rs-early", kind: "zone", phase: "http_request_dynamic_redirect", version: "1" }, { id: "rs-late", kind: "zone", phase: "http_response_headers_transform", version: "1" });
  for (const id of ["rs-early", "rs-late"]) cloud.item("rulesets.zone_get", ZONE_A, { id, version: "1", rules: [] }, id);
  const policy = policyOf((await scan({ cloud })).snapshot);
  assert.equal(policy.status, "known");
  assert.deepEqual(policy.rulesets.map((item) => `${item.level}:${item.phase}`), ["zone:http_request_dynamic_redirect", "account:http_request_firewall_custom", "zone:http_request_firewall_custom"]);
  assert.equal(policy.rulesets[1]?.executes.length, 1);
  assert.equal(policy.unordered.length, 1);
});

test("effective policy is undetermined when any input is missing", async (t) => {
  const cases: Record<string, (cloud: ReturnType<typeof demoCloud>) => void> = {
    "account rulesets denied": (cloud) => void (cloud.fault = ({ operation }) => (operation === "rulesets.account_list" ? fail("denied") : undefined)),
    "rule details denied": (cloud) => void (cloud.fault = ({ operation }) => (operation === "rulesets.zone_get" ? fail("denied") : undefined)),
    "a ruleset republished between two reads": (cloud) => void cloud.item("rulesets.zone_get", ZONE_A, { id: "rs-zone", version: "4", rules: [] }, "rs-zone"),
    "an unknown phase": (cloud) => void cloud.rows("rulesets.zone_list", ZONE_A).push({ id: "rs-new", kind: "zone", phase: "http_request_future", version: "1" }),
    "an executed ruleset that does not exist": (cloud) => void cloud.item("rulesets.account_get", ACCOUNT_A, { id: "rs-root", version: "1", rules: [{ action: "execute", enabled: true, action_parameters: { id: "gone" } }] }, "rs-root"),
  };
  for (const [name, change] of Object.entries(cases)) {
    await t.test(name, async () => {
      const cloud = demoCloud();
      change(cloud);
      const policy = policyOf((await scan({ cloud })).snapshot);
      assert.equal(policy.status, "undetermined");
      assert.deepEqual(policy.rulesets, []);
      assert.ok(policy.missing.length > 0);
    });
  }
  const { snapshot } = await scan({ policy: denyWhen((request) => request.operation === "rulesets.account_list") });
  assert.equal(policyOf(snapshot).status, "undetermined");
});

test("Access and Gateway show structure, not people or destinations", async () => {
  const artifacts = new Map<string, Uint8Array>();
  const { snapshot } = await scan({ artifacts });
  const policy = find(snapshot, "security_policy", "access policy");
  assert.deepEqual(policy.attrs["selectors"], ["include:email", "require:geo"]);
  assert.ok(!JSON.stringify(snapshot).includes(CANARY));
  // The exact definition is kept for an authorized replay, under the digest the snapshot shows.
  const bytes = artifacts.get(policy.attrs["rule_digest"] as string);
  assert.ok(bytes !== undefined && Buffer.from(bytes).includes(CANARY));
  // The digest is keyed, so nobody can confirm a guessed address with a plain hash of it.
  for (const [digest, value] of artifacts) assert.notEqual(sha256(value), digest);
  assert.ok(snapshot.edges.some((edge) => edge.kind === "protected_by" && edge.from === find(snapshot, "domain", "app.demo.example").ref));
});

test("an app for a path or a wildcard does not claim to protect a host", async () => {
  for (const domain of ["app.demo.example/admin", "*.demo.example"]) {
    const cloud = demoCloud();
    cloud.rows("access.apps", ACCOUNT_A)[0]!["domain"] = domain;
    const { snapshot } = await scan({ cloud });
    assert.ok(!snapshot.edges.some((edge) => edge.kind === "protected_by" && edge.from === find(snapshot, "domain", "app.demo.example").ref));
    assert.ok(snapshot.gaps.some((gap) => gap.code === "link_missing" && gap.operation === "access.apps"));
  }
});

test("endpoint templates keep their shape and lose their data", () => {
  assert.equal(templateOf("/v1/users/{id}/Invoice-2024?token=x"), "/v1/users/{id}/{masked}");
  assert.equal(templateOf(null), null);
});

test("registrar data waits for a confirmed permission and never shows a contact", async () => {
  const cloud = demoCloud();
  const { snapshot } = await scan({ cloud });
  assert.ok(!cloud.calls.some((call) => call.operation === "registrar.list"));
  assert.ok(snapshot.gaps.some((gap) => gap.code === "permission_unconfirmed" && gap.kind === "domain"));
  const { snapshot: confirmed } = await scan({ scope: scopeA({ approvals: fullApprovals }) });
  assert.equal(find(confirmed, "domain", "demo.example").attrs["registrar_status"], "active");
  assert.ok(!JSON.stringify(confirmed).includes(CANARY));
});

test("TLS settings are all or nothing", async () => {
  const cloud = demoCloud();
  cloud.fault = ({ operation, path }) => (operation === "zone_settings.get" && path["setting_id"] === "ssl" ? fail("denied") : undefined);
  const { snapshot } = await scan({ cloud });
  assert.equal(find(snapshot, "zone").attrs["tls_settings"], undefined);
  assert.ok(snapshot.gaps.some((gap) => gap.operation === "zone_settings.get" && gap.code === "denied"));
});

test("a rule says what it skips or whether it only logs, and an unclear form is unknown", async () => {
  const cases: readonly (readonly [string, unknown, string])[] = [
    ["block", undefined, "none"],
    ["skip", { phases: ["http_ratelimit", "http_request_firewall_managed"] }, "skips:http_ratelimit,http_request_firewall_managed"],
    ["skip", { ruleset: "current" }, "skips:current"],
    ["skip", { phases: [`${CANARY}`] }, "unknown"],
    ["skip", { phases: "http_ratelimit", ruleset: "current" }, "unknown"],
    ["skip", { phases: ["http_ratelimit"], products: ["waf"] }, "unknown"],
    ["skip", undefined, "unknown"],
    ["execute", { id: "rs-managed" }, "acts"],
    ["execute", { id: "rs-managed", overrides: { action: "log" } }, "logs_only"],
    ["execute", { id: "rs-managed", overrides: { action: "log", rules: [{ id: "x", action: "block" }] } }, "unknown"],
    ["execute", { id: "rs-managed", overrides: { enabled: false } }, "unknown"],
  ];
  const rules = cases.map(([action, action_parameters], index) => ({ id: `r${index}`, action, enabled: true, version: "1", expression: "true", ...(action_parameters === undefined ? {} : { action_parameters }) }));
  const cloud = demoCloud().item("rulesets.zone_get", ZONE_A, { id: "rs-zone", version: "3", rules }, "rs-zone");
  const { snapshot } = await scan({ cloud });
  assert.deepEqual(find(snapshot, "security_policy", "zone ruleset").attrs["effects"], cases.map(([, , effect]) => effect));
  assert.ok(!JSON.stringify(snapshot).includes(CANARY));
});

test("a disabled rule stays visible as disabled", async () => {
  const { snapshot } = await scan();
  assert.deepEqual(find(snapshot, "security_policy", "zone ruleset").attrs["actions"], ["block", "skip (disabled)"]);
});

test("two zones of one account do not mix", async () => {
  const other = "e".repeat(32);
  const cloud = demoCloud().item("zones.get", other, { id: other, name: "second.example", status: "active", account: { id: ACCOUNT_A } }).list("dns.list", other, [{ id: "rec-1", type: "A", name: "second.example", content: "192.0.2.1" }]);
  const [account] = scopeA().accounts;
  const { snapshot } = await scan({ cloud, scope: scopeA({ accounts: [{ ...account!, zones: [...account!.zones, { alias: "zone-b", id: other }] }] }) });
  const record = find(snapshot, "dns_record", "second.example");
  assert.equal(record.zone, "zone-b");
  const owners = snapshot.edges.filter((edge) => edge.to === record.ref && edge.kind === "owns").map((edge) => edge.from);
  assert.deepEqual(owners, [find(snapshot, "zone", "second.example").ref]);
});
