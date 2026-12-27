import assert from "node:assert/strict";
import { test } from "node:test";
import { createConnector, preflight, RemoteReads } from "../../index.ts";
import type { NetworkPort, Ports } from "../../index.ts";
import { ACCOUNT_ID, common, demoContext, demoPorts, ManualClock, ok, respond, WORKER_SETTINGS, ZONE_ID } from "../../testing.ts";
import template from "../../architecture/canary.template.json" with { type: "json" };

const good = (over: object = {}) => ({
  ...template, enabled: true, account_id: ACCOUNT_ID, zone_ids: [],
  authorization: { ref: "approval-canary", approved_by: "human-a", starts_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-01T01:00:00Z" },
  operations: ["accounts.tokens.verify", "workers.settings.get"], ...over,
});
const during = (starts_at: string, expires_at: string) => ({ authorization: { ref: "approval-canary", approved_by: "human-a", starts_at, expires_at } });
const refusal = JSON.stringify({ success: false, errors: [], messages: [], result: null });
function host(config: unknown = good(), reply: () => ReturnType<typeof ok> = () => ok(WORKER_SETTINGS)) {
  let sent = 0;
  let credentials = 0;
  const clock = new ManualClock(1_500);
  const network: NetworkPort = { integration: "mock", fetch: async () => { sent += 1; return reply(); } };
  const remote = new RemoteReads(config, network, clock);
  const ports = demoPorts(remote, { credentials: { headersFor: async () => { credentials += 1; return { authorization: "Bearer synthetic-token-0123456789" }; } } });
  const run = () => createConnector({ clock, remote }).invoke(demoContext(), { tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "summary" } }, ports);
  const look = (raw: unknown = config, more: object = {}, over: Partial<Ports> = {}) => preflight(raw, { remote, ...more }, { ...ports, ...over }, clock);
  return { clock, remote, ports, run, look, touched: () => sent + credentials };
}
const blockers = (report: ReturnType<typeof preflight>) => report.findings.filter((each) => each.blocks).map((each) => `${each.code}@${each.at}`);

test("a complete rehearsal is ready, and the check itself touches nothing", async () => {
  const h = host();
  const report = h.look();
  assert.deepEqual([report.ready, report.sent, report.minutes_left, blockers(report)], [true, false, 60, []]);
  assert.deepEqual(report.findings.map((each) => each.code), ["network_is_mock", "ledger_not_durable"]);
  assert.deepEqual([report.requests_left, report.operations], [20, { allowed: ["accounts.tokens.verify", "workers.settings.get"], excluded: [] }]);
  assert.equal(h.touched(), 0);
  assert.equal((await h.run()).status, "ok");
});

test("everything that is missing is named at once", () => {
  const report = preflight(template);
  assert.equal(report.ready, false);
  assert.deepEqual(blockers(report), [
    "canary_off@enabled", "authorization_missing@authorization", "account_missing@account_id", "port_missing@ports.policy", "port_missing@ports.journal",
    "port_missing@ports.redactor", "port_missing@ports.budget", "port_missing@ports.credentials", "transport_not_connected@ports.transport",
  ]);
});

test("an invalid configuration is explained by place and never quoted", () => {
  const secret = "synthetic-token-0123456789";
  const report = host().look({ ...good(), account_id: secret, operations: ["accounts.tokens.verify", "workers.secrets.put", secret], [secret]: 1, limits: { ...template.limits, requests: 9_999 } });
  assert.equal(report.ready, false);
  assert.equal(report.config_digest, null);
  assert.deepEqual(new Set(blockers(report)), new Set(["config_invalid@account_id", "operation_not_eligible@operations.1", "operation_not_eligible@operations.2", "config_invalid@limits.requests", "config_invalid@(whole document)"]));
  assert.ok(!JSON.stringify(report).includes(secret));
  assert.ok(!JSON.stringify(host().look()).includes(ACCOUNT_ID));
});

test("each blocker is also what the transport refuses", async (t) => {
  const cases: readonly (readonly [string, object, string])[] = [
    ["not started", during("2026-01-01T00:01:00Z", "2026-01-01T01:00:00Z"), "not_started@authorization.starts_at"],
    ["expired", during("2025-12-31T23:00:00Z", "2026-01-01T00:00:00Z"), "expired@authorization.expires_at"],
    ["off", { enabled: false }, "canary_off@enabled"],
  ];
  for (const [name, over, blocker] of cases) {
    await t.test(name, async () => {
      const h = host(good(over));
      assert.deepEqual(blockers(h.look()), [blocker]);
      const result = await h.run();
      assert.ok(result.status === "error" && result.error.reason === "remote_disabled");
      assert.equal(h.touched(), 0);
    });
  }
  await t.test("the credential was refused", async () => {
    const h = host(good(), () => respond(401, refusal));
    await h.run();
    assert.deepEqual(blockers(h.look()), ["stopped@remote"]);
  });
  await t.test("a permission is missing", async () => {
    const h = host(good(), () => respond(403, refusal));
    await h.run();
    assert.deepEqual(blockers(h.look()), ["operation_forbidden@workers.settings.get"]);
    assert.deepEqual([h.look().requests_left, h.look().operations], [19, { allowed: ["accounts.tokens.verify"], excluded: ["workers.settings.get"] }]);
  });
});

test("zones, quarantine, time and another configuration", () => {
  const routes = good({ operations: ["accounts.tokens.verify", "workers.routes.list"] });
  assert.deepEqual(blockers(host(routes).look()), ["zone_missing@workers.routes.list"]);
  const zoned = { ...routes, zone_ids: [ZONE_ID] };
  assert.deepEqual(blockers(host(zoned).look()), []);
  assert.deepEqual(blockers(host().look(undefined, { quarantined: new Set(["workers.settings.get"]) })), ["operation_quarantined@workers.settings.get"]);
  assert.deepEqual(blockers(host().look(good({ operations: ["workers.settings.get"] }))), ["config_differs@remote"]);
  const late = host(good(during("2025-12-31T23:00:00Z", "2026-01-01T00:04:00Z"))).look();
  assert.deepEqual([late.ready, late.findings.some((each) => each.code === "ends_soon")], [true, true]);
  const other = host();
  assert.deepEqual(blockers(host().look(undefined, {}, { transport: other.remote })), ["transport_not_connected@ports.transport"]);
});

test("advice does not block", () => {
  const report = host(good({ operations: ["workers.settings.get", "workers.scripts.list"], zone_ids: [ZONE_ID], limits: { ...template.limits, requests: 1 } })).look();
  assert.equal(report.ready, true);
  assert.deepEqual(report.findings.filter((each) => !each.blocks).map((each) => each.code).sort(), ["ledger_not_durable", "network_is_mock", "no_credential_check", "requests_too_few", "zone_unused"]);
});
