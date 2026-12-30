import assert from "node:assert/strict";
import { mock, test } from "node:test";
import { createConnector, ELIGIBLE, httpsNetwork, OPERATIONS, RateAccountant, RemoteReads } from "../../index.ts";
import type { Answer, ConnectorError, Kind, NetworkPort, Ports, ProviderRequest, ProviderResponse, Result, ToolHandlers } from "../../index.ts";
import {
  ACCOUNT_ID, common, demoContext, demoPorts, DemoPolicy, foreignContext, FOREIGN_ACCOUNT_ID, ManualClock, ok, respond, RESOURCES, WORKER_SETTINGS, ZONE_ID,
} from "../../testing.ts";
import { canonical } from "../../contracts/v1/canonical.ts";
import type { Json } from "../../contracts/v1/canonical.ts";
import { VolatileLedger } from "../../transport/canary.ts";
import { Deadline } from "../../transport/clock.ts";
import { CursorSealer } from "../../transport/cursor.ts";
import { Gateway } from "../../transport/gateway.ts";
import template from "../../architecture/canary.template.json" with { type: "json" };

const TOKEN = "synthetic-token-0123456789";
const config = (over: object = {}, limits: object = {}) => ({
  ...template, enabled: true, account_id: ACCOUNT_ID, zone_ids: [ZONE_ID],
  authorization: { ref: "approval-canary", approved_by: "human-a", starts_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-01T01:00:00Z" },
  operations: ["workers.settings.get", "d1.databases.list", "workers.routes.list", "zones.list", "accounts.tokens.verify", "graphql.workers.invocations"],
  limits: { ...template.limits, ...limits }, ...over,
});
type Sent = { url: string; method: string; headers: Readonly<Record<string, string>> };
type Reply = ProviderResponse | Error | "hang";
class FakeNetwork implements NetworkPort {
  readonly integration = "mock" as const;
  readonly sent: Sent[] = [];
  readonly #reply: (sent: Sent, index: number) => Reply;
  constructor(reply: (sent: Sent, index: number) => Reply) {
    this.#reply = reply;
  }
  fetch: NetworkPort["fetch"] = (url, { method, headers }) => {
    this.sent.push({ url, method, headers });
    const reply = this.#reply(this.sent.at(-1)!, this.sent.length - 1);
    return reply === "hang" ? new Promise(() => {}) : reply instanceof Error ? Promise.reject(reply) : Promise.resolve(reply);
  };
}
const reason = (result: Result) => (result.status === "error" ? result.error.reason : result.status);
const summary = { tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "summary" } };
const databases = (limit = 100) => ({ tool: "cf_list", input: { ...common(), kind: "d1_database", page: { limit } } });

function setup(reply: (sent: Sent, index: number) => Reply = () => ok(WORKER_SETTINGS), canary: unknown = config(), over: Partial<Ports> = {}) {
  const network = new FakeNetwork(reply);
  const clock = new ManualClock(1_500);
  const remote = new RemoteReads(canary, network, clock);
  let credentials = 0;
  const ports = demoPorts(remote, { credentials: { headersFor: async () => { credentials += 1; return { authorization: `Bearer ${TOKEN}` }; } }, ...over });
  const connector = createConnector({ clock, remote });
  return { network, remote, clock, ports, connector, credentials: () => credentials, run: (request: unknown, context = demoContext()) => connector.invoke(context, request, ports) };
}

test("the template is off, and an off canary sends nothing and asks for no credential", async () => {
  assert.deepEqual([template.enabled, template.authorization, template.account_id], [false, null, null]);
  const { run, network, credentials } = setup(undefined, template);
  assert.equal(reason(await run(summary)), "remote_disabled");
  assert.deepEqual([network.sent.length, credentials()], [0, 0]);
});

test("a configuration can only name reads, one account and a short time", () => {
  const bad: Readonly<Record<string, object>> = {
    "a change": config({ operations: ["workers.scripts.delete"] }), "a gated read": config({ operations: ["d1.query.read"] }), "object names": config({ operations: ["r2.objects.list"] }),
    "an unconfirmed operation": config({ operations: ["accounts.list"] }), "an unknown operation": config({ operations: ["everything"] }), nothing: config({ operations: [] }),
    "no authorization": config({ authorization: null }), "no account": config({ account_id: null }), "an extra field": config({ token: TOKEN }), production: config({ environment: "prod" }),
    "two days": config({ authorization: { ref: "approval-canary", approved_by: "human-a", starts_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-03T00:00:00Z" } }),
    "too many requests": config({}, { requests: 100_000 }),
  };
  for (const [name, each] of Object.entries(bad)) assert.throws(() => new RemoteReads(each, new FakeNetwork(() => "hang")), TypeError, name);
  assert.ok(ELIGIBLE.every((id) => !OPERATIONS.get(id)!.mutates && OPERATIONS.get(id)!.state === "supported"));
});

test("a read goes out through the SDK's request to the fixed origin with one credential", async () => {
  const { run, network, remote } = setup();
  const result = (await run(summary)) as Answer;
  assert.deepEqual([result.status, result.integration], ["ok", "mock"]);
  const [sent] = network.sent;
  assert.equal(sent?.url, `https://api.cloudflare.com/client/v4/accounts/${ACCOUNT_ID}/workers/scripts/worker-a/settings`);
  assert.deepEqual(Object.keys(sent!.headers).sort(), ["accept", "api-version", "authorization"]);
  const [request] = remote.evidence.requests;
  assert.deepEqual([request?.operation, request?.outcome, request?.status], ["workers.settings.get", "answered", 200]);
  assert.match(request!.response_digest!, /^[0-9a-f]{64}$/);
  assert.equal(remote.evidence.qualifies, false);
  assert.ok(![TOKEN, ACCOUNT_ID, "worker-a"].some((each) => JSON.stringify(remote.evidence).includes(each)));
});

test("nothing outside the authorization is sent", async (t) => {
  await t.test("an operation that is not listed", async () => {
    const { run, network, credentials } = setup(undefined, config({ operations: ["workers.settings.get"] }));
    assert.equal(reason(await run(databases())), "remote_disabled");
    assert.deepEqual([network.sent.length, credentials()], [0, 0]);
  });
  await t.test("another account", async () => {
    const { run, network } = setup();
    assert.equal(reason(await run({ tool: "cf_inspect", input: { ...common(), ref: "ref-b", view: "summary" } }, foreignContext())), "resource_not_assigned");
    assert.equal(network.sent.length, 0);
  });
  await t.test("another zone", async () => {
    const { run, network } = setup(() => ok([]), config({ zone_ids: [] }));
    assert.equal(reason(await run({ tool: "cf_list", input: { ...common(), kind: "worker_route", parentRef: "zone-a", page: { limit: 10 } } })), "resource_not_assigned");
    assert.equal(network.sent.length, 0);
  });
  await t.test("before and after its time", async () => {
    for (const [starts_at, expires_at] of [["2026-01-01T00:01:00Z", "2026-01-01T01:00:00Z"], ["2025-12-31T01:00:00Z", "2026-01-01T00:00:00Z"]]) {
      const { run, network, credentials } = setup(undefined, config({ authorization: { ref: "approval-canary", approved_by: "human-a", starts_at, expires_at } }));
      assert.equal(reason(await run(summary)), "remote_disabled");
      assert.deepEqual([network.sent.length, credentials()], [0, 0]);
    }
  });
  await t.test("more requests than allowed", async () => {
    const { run, network } = setup(undefined, config({}, { requests: 2 }));
    await run(summary);
    await run(summary);
    assert.equal(reason(await run(summary)), "budget_exhausted");
    assert.equal(network.sent.length, 2);
  });
  await t.test("a change, even with approval", async () => {
    const { ports, network, connector } = setup();
    const handlers: ToolHandlers = { cf_deploy: async () => { throw new Error("must not run"); } };
    const request = { tool: "cf_deploy", input: { ...common(), planDigest: "1".repeat(64), bundleDigest: "2".repeat(64), approvalRef: "approval-1", idempotencyKey: "key-0123456789abcdef" } };
    const result = await connector.invoke(demoContext({ capabilities: ["R", "D"] }), request, { ...ports, handlers, policy: new DemoPolicy({ approve: "D" }) });
    assert.equal(reason(result), "remote_disabled");
    assert.equal(network.sent.length, 0);
  });
});

test("the transport checks the finished request itself", async (t) => {
  const url = `https://api.cloudflare.com/client/v4/accounts/${ACCOUNT_ID}/workers/scripts/worker-a/settings`;
  const good: ProviderRequest = { operationId: "workers.settings.get", audience: "rest", method: "GET", url, headers: { authorization: `Bearer ${TOKEN}` }, body: null };
  const cases: Readonly<Record<string, Partial<ProviderRequest>>> = {
    "another origin": { url: url.replace("api.cloudflare.com", "example.com") }, "plain HTTP": { url: url.replace("https:", "http:") },
    "a login in the address": { url: url.replace("https://", "https://a:b@") }, "another account": { url: url.replace(ACCOUNT_ID, FOREIGN_ACCOUNT_ID) },
    "another path": { url: url.replace("/settings", "/secrets") }, "a path that climbs": { url: url.replace("worker-a", "x%2f..%2fy") }, "another method": { method: "PATCH" },
    "a body": { body: Buffer.from("{}") }, "all zones": { operationId: "zones.list", url: "https://api.cloudflare.com/client/v4/zones" },
    "zones of another account": { operationId: "zones.list", url: `https://api.cloudflare.com/client/v4/zones?account.id=${FOREIGN_ACCOUNT_ID}` },
    "a free query": { operationId: "graphql.workers.invocations", audience: "graphql", method: "POST", url: "https://api.cloudflare.com/client/v4/graphql", body: Buffer.from(JSON.stringify({ query: "{ viewer { accounts { settings } } }", variables: { tag: ACCOUNT_ID } })) },
    "an argument that was not reviewed": { url: `${url}?include=secrets` }, "a trailing dot": { url: url.replace("cloudflare.com", "cloudflare.com.") }, "another port": { url: url.replace("cloudflare.com", "cloudflare.com:8443") },
    "a longer host": { url: url.replace("cloudflare.com", "cloudflare.com.example.com") }, "a fragment": { url: `${url}#x` }, "an encoded slash": { url: url.replace("worker-a", "x%2Fy") }, "an encoded percent": { url: url.replace("worker-a", "x%252Fy") },
    "a page that is too large": { operationId: "zones.list", url: `https://api.cloudflare.com/client/v4/zones?account.id=${ACCOUNT_ID}&per_page=5000` },
    "an argument given twice": { operationId: "zones.list", url: `https://api.cloudflare.com/client/v4/zones?account.id=${ACCOUNT_ID}&account.id=${FOREIGN_ACCOUNT_ID}` },
    "another API version": { headers: { authorization: `Bearer ${TOKEN}`, "api-version": "2020-01-01" } },
    "no credential": { headers: {} }, "two header lines": { headers: { authorization: `Bearer ${TOKEN}\r\nx: y` } },
  };
  for (const [name, over] of Object.entries(cases)) {
    await t.test(name, async () => {
      const { remote, network } = setup();
      await assert.rejects(remote.send({ ...good, ...over }, new AbortController().signal));
      assert.equal(network.sent.length, 0);
      assert.equal(Object.values(remote.evidence.refused).reduce((a, b) => a + b, 0), 1);
    });
  }
  const { remote, network } = setup();
  await remote.send(good, new AbortController().signal);
  assert.equal(network.sent.length, 1);
});

test("a cursor that is not valid costs no request, also where the provider has no pages", async () => {
  const list = (cursor?: string) => ({ tool: "cf_list", input: { ...common(), kind: "worker", page: { limit: 1, ...(cursor && { cursor }) } } });
  const { run, network } = setup(() => ok([{ id: "worker-a" }, { id: "worker-b" }]), config({ operations: ["workers.scripts.list"] }));
  const worker = RESOURCES.find((each) => each.ref === "ref-a")!;
  const context = demoContext({ resources: [...RESOURCES, { ...worker, ref: "ref-second", nativeId: "worker-b" }] });
  const first = (await run(list(), context)) as Answer;
  const { nextCursor } = first.coverage!;
  assert.ok(nextCursor);
  const middle = Math.floor(nextCursor.length / 2);
  const altered = nextCursor.slice(0, middle) + (nextCursor[middle] === "A" ? "B" : "A") + nextCursor.slice(middle + 1);
  assert.equal(reason(await run(list(altered), context)), "cursor_invalid");
  assert.equal(network.sent.length, 1);
  assert.equal(reason(await run(list(nextCursor), context)), "ok");
  assert.equal(network.sent.length, 2);
});

test("a redirect ends the canary, and its target is never asked", async () => {
  for (const status of [301, 302, 307, 308, 0]) {
    const { run, network, remote } = setup(() => respond(status, "", { location: "https://example.com/" }));
    assert.equal(reason(await run(summary)), "provider_schema_changed");
    assert.equal(reason(await run(summary)), "provider_schema_changed");
    assert.deepEqual([network.sent.length, remote.evidence.stopped, remote.evidence.requests[0]?.outcome], [1, "provider_schema_changed", "redirect_refused"]);
  }
});

test("a refused credential is never tried again", async () => {
  const expired = setup(() => respond(401, '{"success":false,"errors":[{"code":10000}]}'));
  assert.equal(reason(await expired.run(summary)), "provider_unauthenticated");
  assert.equal(reason(await expired.run(databases())), "provider_unauthenticated");
  assert.deepEqual([expired.network.sent.length, expired.credentials()], [1, 1]);
  // A missing permission concerns one operation. The others go on.
  const forbidden = setup((sent) => (sent.url.includes("/d1/") ? respond(403, "") : ok(WORKER_SETTINGS)));
  assert.equal(reason(await forbidden.run(databases())), "provider_forbidden");
  assert.equal(reason(await forbidden.run(databases())), "provider_forbidden");
  assert.equal(reason(await forbidden.run(summary)), "ok");
  assert.equal(forbidden.network.sent.length, 2);
});

test("size, time and retries are limited by the configuration", async (t) => {
  await t.test("declared size", async () => {
    const { run, remote } = setup(() => respond(200, "", { "content-length": "99999999999999999999" }));
    assert.equal(reason(await run(summary)), "response_too_large");
    assert.equal(remote.evidence.requests[0]?.outcome, "too_large");
  });
  await t.test("real size", async () => {
    const { run, remote } = setup(() => respond(200, "x".repeat(5000)), config({}, { response_bytes: 1024 }));
    assert.equal(reason(await run(summary)), "response_too_large");
    assert.equal(remote.evidence.requests[0]?.response_digest, null);
  });
  await t.test("a network that never answers", async () => {
    const { run, remote } = setup(() => "hang", config({}, { timeout_ms: 1000, retries_per_call: 0 }));
    assert.equal(reason(await run(summary)), "provider_unavailable");
    assert.deepEqual(remote.evidence.requests.map((each) => [each.outcome, each.duration_ms]), [["failed", 1000]]);
  });
  await t.test("retries", async () => {
    for (const [retries, requests] of [[0, 1], [1, 2], [4, 3]] as const) {
      const { run, network } = setup(() => respond(503, ""), config({}, { retries_per_call: retries }));
      assert.equal(reason(await run(summary)), "provider_unavailable");
      assert.equal(network.sent.length, requests);
    }
  });
});

test("an error of the network never carries the credential", async () => {
  const { run, ports } = setup(() => new Error(`request with Bearer ${TOKEN} failed`));
  const result = await run(summary);
  assert.ok(!JSON.stringify([result, ports.journal]).includes(TOKEN));
});

test("the real network is refused unless this connector was given it", async () => {
  const fetched = mock.method(globalThis, "fetch", async () => new Response(JSON.stringify({ success: true, errors: [], messages: [], result: WORKER_SETTINGS }), { headers: { "content-type": "application/json" } }));
  try {
    const clock = new ManualClock(20_000);
    const ledger = new (class extends VolatileLedger {
      override readonly durable = true as never;
    })();
    const remote = new RemoteReads(config(), httpsNetwork(), clock, ledger);
    const ports = demoPorts(remote, { credentials: { headersFor: async () => ({ authorization: `Bearer ${TOKEN}` }) } });
    assert.equal(reason(await createConnector({ clock }).invoke(demoContext(), summary, ports)), "remote_disabled");
    // Without a ledger that outlives the process the real network is not used at all.
    for (const kept of [undefined, new VolatileLedger()]) {
      const loose = new RemoteReads(config(), httpsNetwork(), clock, kept);
      assert.equal(reason(await createConnector({ clock, remote: loose }).invoke(demoContext(), summary, { ...ports, transport: loose })), "dependency_missing");
    }
    const other = new RemoteReads(config(), httpsNetwork(), clock, ledger);
    assert.equal(reason(await createConnector({ clock, remote: other }).invoke(demoContext(), summary, ports)), "remote_disabled");
    assert.equal(fetched.mock.callCount(), 0);
    // `fetch` is replaced here, so nothing leaves the machine although the label says live.
    const result = await createConnector({ clock, remote }).invoke(demoContext(), summary, ports);
    assert.deepEqual([result.status, result.integration], ["ok", "live"]);
    const [, init] = fetched.mock.calls[0]!.arguments as unknown as [string, RequestInit];
    assert.deepEqual([init.redirect, init.credentials, init.method], ["manual", "omit", "GET"]);
  } finally {
    fetched.mock.restore();
  }
  assert.throws(() => createConnector({ remote: { integration: "live" } as never }), TypeError);
});

/** The variable parts of a path that name a resource, and what stands in for the others. */
const NAMED: Readonly<Record<string, Kind>> = {
  script_name: "worker", external_script_id: "worker", project_name: "pages_project", database_id: "d1_database", queue_id: "queue", dns_record_id: "dns_record",
};
const FREE: Readonly<Record<string, string>> = { setting_id: "ssl", ruleset_phase: "http_request_firewall_custom", deployment_id: "deployment-a" };

test("every eligible read passes both checks for a resource of the account", async (t) => {
  const zoned = { ...RESOURCES.find((r) => r.kind === "zone")!, nativeId: "e".repeat(32) };
  const resources = [
    ...RESOURCES.map((r) => (r.kind === "worker" ? { ...r, otherIds: { external_script_id: "f".repeat(32) } } : r)),
    { ...zoned, ref: "rules-z", kind: "zone_ruleset" as const }, { ...zoned, ref: "rules-a", kind: "account_ruleset" as const }, { ...zoned, ref: "record-a", kind: "dns_record" as const },
  ];
  const context = demoContext({ resources });
  for (const id of ELIGIBLE) {
    await t.test(id, async () => {
      const operation = OPERATIONS.get(id)!;
      const { ports, clock, remote, network } = setup(() => ok([]), config({ operations: ELIGIBLE }));
      const parts = [...operation.path.matchAll(/\{([a-z_]+)\}/g)].map((match) => match[1]!);
      const kind = parts.map((name) => (name === "ruleset_id" ? (id.startsWith("zones") ? "zone_ruleset" : "account_ruleset") : NAMED[name])).find(Boolean)
        ?? (parts.includes("zone_id") ? "zone" : id.startsWith("graphql.workers") ? "worker" : id.startsWith("graphql.d1") ? "d1_database" : "account");
      const authorization = await new DemoPolicy({ operations: [id] }).authorize(
        { context, call: summary as never, privilege: "R", operations: [id], targets: [], subject: null, plan: null }, new AbortController().signal,
      );
      assert.ok(authorization.decision === "allow");
      const deadline = new Deadline(clock, 10_000);
      const gateway = new Gateway({
        context, authorization, operations: [id], ports, deadline, clock, remote, rates: new RateAccountant(), sealer: new CursorSealer(new Uint8Array(32)), cursorBinding: "x",
        enabledOperations: new Set(), quarantined: new Set(),
      });
      await gateway.read(id, {
        target: context.resources.find((r) => r.kind === kind)!,
        path: Object.fromEntries(parts.flatMap((name) => (FREE[name] ? [[name, FREE[name]]] : []))),
        query: Object.fromEntries([...operation.requiredQuery.map((name) => [name, "2026-01-01"]), ...(id === "zones.list" ? [["account.id", ACCOUNT_ID]] : [])]),
        ...(operation.audience === "graphql" ? { body: { start: "2026-01-01T00:00:00Z", end: "2026-01-01T01:00:00Z" } } : {}),
      }).catch((error: ConnectorError) => assert.equal(error.reason, "provider_schema_changed", "only the empty answer may be wrong"));
      deadline.end();
      assert.equal(network.sent.length, 1);
    });
  }
});

test("the pinned GraphQL reader requires bounded typed variables before a reservation", async (t) => {
  const operationId = "graphql.workers.invocations";
  const { DOCUMENTS, ROW_LIMIT } = await import("../../transport/providers/graphql.ts");
  const document = DOCUMENTS[operationId]!;
  const good = { limit: ROW_LIMIT, tag: ACCOUNT_ID, scriptName: "worker-a", start: "2026-01-01T00:00:00Z", end: "2026-01-01T01:00:00Z" };
  const make = (variables: Json): ProviderRequest => ({
    operationId, audience: "graphql", method: "POST", url: "https://api.cloudflare.com/client/v4/graphql",
    headers: { authorization: `Bearer ${TOKEN}`, "content-type": "application/json" },
    body: Buffer.from(canonical({ query: document.text, variables })),
  });
  const { remote, network } = setup();
  const invalid = {
    "limit outside the read contract": { ...good, limit: ROW_LIMIT + 1 },
    "unknown variable": { ...good, extra: true },
    "mismatched variable type": { ...good, scriptName: 1 },
    "invalid calendar value": { ...good, start: "2026-02-31T00:00:00Z" },
    "reversed interval": { ...good, end: good.start },
  };
  for (const [label, variables] of Object.entries(invalid)) {
    await t.test(label, async () => {
      await assert.rejects(remote.send(make(variables), new AbortController().signal), { reason: "resource_not_assigned" });
      assert.deepEqual([network.sent.length, remote.evidence.requests.length], [0, 0]);
    });
  }
  const repeated = Buffer.from(make(good).body!).toString().replace('"limit":1000', '"limit":1000,"limit":1000');
  await assert.rejects(remote.send({ ...make(good), body: Buffer.from(repeated) }, new AbortController().signal), { reason: "resource_not_assigned" });
  assert.equal(remote.evidence.requests.length, 0);
  const answer = await remote.send(make(good), new AbortController().signal);
  for await (const _ of answer.body) { /* finish the reservation */ }
  assert.deepEqual([network.sent.length, remote.evidence.requests[0]?.outcome], [1, "answered"]);
});

test("a truncated identity body remains charged as interrupted in the canary evidence", async () => {
  const { run, remote, network } = setup(() => respond(200, "{}", { "content-type": "application/json", "content-length": "32" }),
    config({}, { requests: 1, retries_per_call: 0 }));
  assert.equal(reason(await run(summary)), "response_interrupted");
  assert.deepEqual(remote.evidence.requests.map(({ reservation, outcome, bytes, response_digest }) =>
    [reservation, outcome, bytes, response_digest]), [[1, "interrupted", 2, null]]);
  assert.equal(reason(await run(summary)), "budget_exhausted");
  assert.equal(network.sent.length, 1);
});

test("the timeout includes the wait for a reservation", async () => {
  const clock = new ManualClock();
  const network = new FakeNetwork(() => ok(WORKER_SETTINGS));
  class SlowLedger extends VolatileLedger {
    override reserve(...args: Parameters<VolatileLedger["reserve"]>): number {
      clock.advance(101);
      return super.reserve(...args);
    }
  }
  const remote = new RemoteReads(config({}, { timeout_ms: 100, requests: 1 }), network, clock, new SlowLedger());
  const request: ProviderRequest = {
    operationId: "workers.settings.get", audience: "rest", method: "GET",
    url: `https://api.cloudflare.com/client/v4/accounts/${ACCOUNT_ID}/workers/scripts/worker-a/settings`,
    headers: { authorization: `Bearer ${TOKEN}` }, body: null,
  };
  await assert.rejects(remote.send(request, new AbortController().signal), { reason: "provider_unavailable" });
  assert.equal(network.sent.length, 0);
  assert.deepEqual(remote.evidence.requests.map(({ reservation, outcome, status }) => [reservation, outcome, status]), [[1, "failed", null]]);
  await assert.rejects(remote.send(request, new AbortController().signal), { reason: "budget_exhausted" });
});

test("an invalid provider status is charged without a success receipt", async () => {
  const { run, remote } = setup(() => respond(700, ""), config({}, { retries_per_call: 0 }));
  assert.equal(reason(await run(summary)), "provider_schema_changed");
  assert.deepEqual(remote.evidence.requests.map(({ outcome, status }) => [outcome, status]), [["failed", null]]);
});
