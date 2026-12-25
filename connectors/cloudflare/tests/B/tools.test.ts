/**
 * All 18 tools behind Session A's real `invoke`. Every tool has a handler here that only counts its runs, so a refusal
 * is a decision and not a missing handler. integration: mock
 */
import assert from "node:assert/strict";
import { test } from "node:test";
import { createHostContext, TOOL_NAMES, type HostContextInput, type Json, type Ports, type ProviderRequest, type ToolHandlers, type ToolName } from "../../index.ts";
import { ConnectorError } from "../../contracts/v1/errors.ts";
import { respond } from "../../testing.ts";
import { createHandlers } from "../../metrics/connector.ts";
import { digest } from "../../policy/canonical.ts";
import { asksOnlyFor, ConnectorAuthority, TOOLS_ADMITTED } from "../../policy/connector.ts";
import { type Operation, OPERATIONS } from "../../policy/operations.ts";
import { stamp } from "../../policy/shape.ts";
import { jobRef } from "../../policy/state.ts";
import * as a from "../../index.ts";
import { expectation, good } from "./posture.cases.ts";
import { releaseProfile, Releases, why } from "./release.ts";
import { type Draft, NOW } from "./world.ts";

const window = { start: stamp(NOW - 3600), end: stamp(NOW) };
const page = { limit: 20 };
const D = digest("anything");
type Call = readonly [tool: ToolName, input: (x: Releases) => object];
const READS: Record<string, Call> = {
  capabilities: ["cf_capabilities", () => ({ page })],
  search: ["cf_search", () => ({ kinds: ["worker"], prefix: "a", page })],
  list: ["cf_list", () => ({ kind: "worker", page })],
  inspect: ["cf_inspect", (x) => ({ ref: x.w.ref("worker-a"), view: "summary" })],
  metrics: ["cf_metrics", (x) => ({ refs: [x.w.ref("worker-a")], metric: "requests", window, bucketSeconds: 3600, page })],
  "queue metrics": ["cf_metrics", (x) => ({ refs: [x.w.ref("queue-a")], metric: "queueDepth", window, bucketSeconds: 3600, page })],
  "database metrics": ["cf_metrics", (x) => ({ refs: [x.w.ref("d1-a")], metric: "usage", window, bucketSeconds: 86_400, page })],
  health: ["cf_health", (x) => ({ ref: x.w.ref("worker-a"), checkId: "ready", window })],
};
const SENSITIVE: Record<string, Call> = {
  identity: ["cf_verify_identity", () => ({})],
  source: ["cf_worker_source", (x) => ({ ref: x.w.ref("worker-a"), expectedRevision: D })],
  "security metrics": ["cf_metrics", (x) => ({ refs: [x.w.ref("zone-a")], metric: "security", window, bucketSeconds: 3600, page })],
  "deployment events": ["cf_events", (x) => ({ ref: x.w.ref("worker-a"), category: "deployment", window, page })],
  "security events": ["cf_events", (x) => ({ ref: x.w.ref("zone-a"), category: "security", window, page })],
  "audit events": ["cf_events", (x) => ({ ref: x.w.ref("acct-a"), category: "audit", window, page })],
  // The policy admits it. Session A's register holds the billing reads back, so no handler can send one.
  cost: ["cf_cost", (x) => ({ accountRef: x.w.ref("acct-a"), window, mode: "reported", page })],
  assess: ["cf_assess", () => ({ snapshotDigest: D, ruleSetDigest: D, page })],
};
/** They need a permission that can also write, so this policy never gives it. */
const CLOSED: Record<string, Call> = {
  logs: ["cf_events", (x) => ({ ref: x.w.ref("worker-a"), category: "log", window, page })],
  traces: ["cf_events", (x) => ({ ref: x.w.ref("worker-a"), category: "trace", window, page })],
};
const PROPOSALS: Record<string, Call> = {
  plan: ["cf_plan", (x) => ({ action: "deploy", ref: x.w.ref("worker-a"), desiredDigest: D, baseDigest: D })],
  "plan of a new resource": ["cf_plan", (x) => ({ action: "create", parentRef: x.w.ref("acct-a"), desiredDigest: D, baseDigest: D })],
  validate: ["cf_validate", (x) => ({ planDigest: digest(x.release([x.draft("worker-a", "demo-gefi", "deploy", [100])])[0]!) })],
  "incident draft": ["cf_incident", () => ({ mode: "draft", findingRefs: ["finding-one"], timelineDigest: D })],
};
const key = "key-0000000000000001";
const CHANGES: Record<string, Call> = {
  apply: ["cf_apply", () => ({ planDigest: D, approvalRef: "approval-invented", idempotencyKey: key })],
  deploy: ["cf_deploy", () => ({ planDigest: D, bundleDigest: D, approvalRef: "approval-invented", idempotencyKey: key })],
  rollback: ["cf_rollback", () => ({ planDigest: D, versionRef: "version-one", approvalRef: "approval-invented", idempotencyKey: key })],
  "incident submission": ["cf_incident", () => ({ mode: "submit", findingRefs: ["finding-one"], timelineDigest: D, approvalRef: "approval-invented" })],
};
const JOBS: Record<string, Call> = {
  "job status": ["cf_job", (x) => ({ jobRef: jobRef(digest(x.single([100]).plan)), action: "status" })],
  "job stop": ["cf_job", (x) => ({ jobRef: jobRef(digest(x.single([100]).plan)), action: "stop" })],
};

function start(t: { after: (f: () => void) => void }, edit?: (p: Draft) => void, owner = true) {
  const whole = (p: Draft): void => {
    for (const o of p.operations) if (["verify_identity", "read_events", "read_cost"].includes(o.operation)) (o as { kinds: string[] }).kinds = [...o.kinds, "account"];
    // The owner of a whole zone may see its events. The common profile only shares one.
    if (owner) p.resources.push({ ...p.resources[0]!, alias: "own-zone", label: "own zone", kind: "zone", zone: "zone-a", id: p.zones[0]!.id });
    edit?.(p);
  };
  const x = new Releases([releaseProfile("demo-gefi", "dev", whole), releaseProfile("demo-two")], "dev");
  t.after(x.close);
  const ran: string[] = [];
  const counting = Object.fromEntries(TOOL_NAMES.map((tool) => [tool, async () => { ran.push(tool); throw new ConnectorError("dependency_missing"); }])) as unknown as ToolHandlers;
  const ports: Ports = { ...x.ports, handlers: counting };
  const ask = async ([tool, input]: Call, context = x.context()): Promise<{ ran: boolean; why: string }> => {
    ran.length = 0;
    const r = await x.call(tool, input(x), context, ports);
    return { ran: ran.length > 0, why: why(r) };
  };
  return { x, ask, ports };
}
/** One more caller, with exactly these operations. */
const caller = (id: string, operations: readonly Operation[], sensitive = false) => (p: Draft): void => void p.principals.push({ id: `${p.project}-${id}`, kind: "agent", operations: [...operations], sensitive });

test("the port names every tool of the contract, and each of them appears here", () => {
  assert.deepEqual([...TOOLS_ADMITTED].sort(), [...TOOL_NAMES].sort());
  const used = [READS, SENSITIVE, CLOSED, PROPOSALS, CHANGES, JOBS].flatMap((g) => Object.values(g).map(([tool]) => tool));
  assert.deepEqual([...new Set(used)].sort(), [...TOOL_NAMES].sort());
});

test("a grant opens exactly its own tools, and nothing is open without one", async (t) => {
  const { x, ask } = start(t, (p) => { caller("full", OPERATIONS, true)(p); caller("bare", ["list"])(p); });
  for (const [name, call] of Object.entries(READS)) {
    assert.deepEqual([name, (await ask(call)).ran], [name, true]);
    if (!["capabilities", "search", "list"].includes(name)) assert.deepEqual([name, await ask(call, x.context("demo-gefi", "bare"))], [name, { ran: false, why: "policy_denied" }]);
  }
  for (const [name, call] of Object.entries(SENSITIVE)) {
    assert.equal((await ask(call)).ran, false, `${name}: no sensitive reads for this caller`);
    assert.deepEqual([name, (await ask(call, x.context("demo-gefi", "full"))).ran], [name, true]);
    assert.equal((await ask(call, x.context("demo-gefi", "bare"))).ran, false, name);
  }
  for (const [name, call] of Object.entries(CLOSED)) assert.equal((await ask(call, x.context("demo-gefi", "full"))).ran, false, name);
  for (const [name, call] of Object.entries(PROPOSALS)) {
    assert.deepEqual([name, (await ask(call)).ran], [name, true]);
    for (const who of ["auditor", "bare"]) assert.equal((await ask(call, x.context("demo-gefi", who))).ran, false, `${name} by ${who}`);
  }
  for (const [name, call] of Object.entries(CHANGES)) for (const who of ["agent", "full", "auditor", "bare"]) assert.equal((await ask(call, x.context("demo-gefi", who))).ran, false, `${name} by ${who}`);
  assert.equal(x.cloud.requests.length, 0);
});

test("one operation of a caller, of a kind or of the profile is enough to close a tool", async (t) => {
  const need: Record<string, Operation> = { metrics: "metrics", health: "health", inspect: "inspect", source: "read_source", identity: "verify_identity", "deployment events": "read_events", "security metrics": "read_events" };
  for (const [name, operation] of Object.entries(need)) {
    const call = (READS[name] ?? SENSITIVE[name])!;
    const kind = name === "identity" ? "account" : name === "security metrics" ? "zone" : "worker";
    const edits: [string, (p: Draft) => void][] = [
      ["the caller", caller("some", OPERATIONS.filter((o) => o !== operation), true)],
      ["the profile", (p) => { caller("some", OPERATIONS, true)(p); p.operations = p.operations.filter((o) => o.operation !== operation); }],
      ["the kind", (p) => { caller("some", OPERATIONS, true)(p); for (const o of p.operations) if (o.operation === operation) (o as { kinds: string[] }).kinds = o.kinds.filter((k) => k !== kind); }],
    ];
    for (const [who, edit] of edits) {
      const { x, ask } = start(t, edit);
      assert.equal((await ask(call, x.context("demo-gefi", "some"))).ran, false, `${name} without ${operation} for ${who}`);
    }
    {
      const { x, ask } = start(t, caller("some", OPERATIONS, true));
      assert.equal((await ask(call, x.context("demo-gefi", "some"))).ran, true, `${name} with it`);
    }
  }
});

test("events of a zone go only to the project that owns the whole zone", async (t) => {
  for (const owner of [true, false]) {
    const { x, ask } = start(t, caller("full", OPERATIONS, true), owner);
    for (const name of ["security metrics", "security events"]) assert.equal((await ask(SENSITIVE[name]!, x.context("demo-gefi", "full"))).ran, owner, name);
  }
});

test("what a client was shown, or claims to have, decides nothing", async (t) => {
  const { x, ask } = start(t, caller("bare", ["list"]));
  const claim = createHostContext({ ...x.authority.contextFor({ kind: "agent", id: "demo-gefi-bare" }, "task-one", "session-one", "demo-gefi", "dev"), capabilities: ["R", "S", "P", "D", "H", "X"] } as HostContextInput);
  for (const [name, call] of Object.entries({ metrics: READS["metrics"]!, health: READS["health"]!, ...SENSITIVE, ...PROPOSALS, ...CHANGES, stop: JOBS["job stop"]! })) assert.equal((await ask(call, claim)).ran, false, name);
  // A grant that ends after the tools were listed ends for the next call, with the same context.
  const context = x.context();
  assert.equal((await ask(READS["metrics"]!, context)).ran, true);
  x.w.withdraw("principal", "demo-gefi-agent");
  assert.equal((await ask(READS["metrics"]!, context)).ran, false);
});

test("a foreign or mixed target closes every tool that names one", async (t) => {
  const { x, ask } = start(t, caller("full", OPERATIONS, true));
  const far = (alias: string) => x.w.ref(alias, "demo-two");
  const calls: Record<string, Call> = {
    metrics: ["cf_metrics", () => ({ refs: [far("worker-a")], metric: "requests", window, bucketSeconds: 3600, page })],
    "one own and one foreign": ["cf_metrics", () => ({ refs: [x.w.ref("worker-a"), far("worker-a")], metric: "requests", window, bucketSeconds: 3600, page })],
    health: ["cf_health", () => ({ ref: far("worker-a"), checkId: "ready", window })],
    events: ["cf_events", () => ({ ref: far("worker-a"), category: "deployment", window, page })],
    source: ["cf_worker_source", () => ({ ref: far("worker-a"), expectedRevision: D })],
    plan: ["cf_plan", () => ({ action: "deploy", ref: far("worker-a"), desiredDigest: D, baseDigest: D })],
    "plan below a foreign account": ["cf_plan", () => ({ action: "create", parentRef: far("acct-a"), desiredDigest: D, baseDigest: D })],
    cost: ["cf_cost", () => ({ accountRef: far("acct-a"), window, mode: "estimated", page })],
    list: ["cf_list", () => ({ kind: "dns_record", parentRef: far("zone-a"), page })],
    "a kind that has no such metric": ["cf_metrics", () => ({ refs: [x.w.ref("queue-a")], metric: "requests", window, bucketSeconds: 3600, page })],
    "a plan of another project": ["cf_validate", () => ({ planDigest: digest(x.release([x.draft("worker-a", "demo-two", "deploy", [100])])[0]!) })],
    "a plan that nobody stored": ["cf_validate", () => ({ planDigest: D })],
  };
  for (const [name, call] of Object.entries(calls)) assert.equal((await ask(call, x.context("demo-gefi", "full"))).ran, false, name);
  assert.equal(x.cloud.requests.length, 0);
});

test("a job shows its release to its project, and only its own caller stops it", async (t) => {
  const { x } = start(t, caller("other", OPERATIONS));
  const m = x.single([10, 100]);
  const ref = jobRef(digest(m.plan));
  const ask = (action: string, project = "demo-gefi", who = "agent") => x.call("cf_job", { jobRef: ref, action }, x.context(project, who));
  assert.notEqual(why(await ask("status")), "ok", "nothing has started");
  assert.equal(why(await x.step(m)), "ok");
  const r = await ask("status");
  assert.ok(r.status === "ok");
  assert.deepEqual((r.data as { state: string; steps: { state: string }[] }).steps.map((s) => s.state), ["succeeded", "succeeded", "queued"]);
  assert.notEqual(why(await ask("status", "demo-two")), "ok");
  assert.notEqual(why(await ask("stop", "demo-two")), "ok");
  assert.notEqual(why(await ask("stop", "demo-gefi", "other")), "ok");
  assert.notEqual(why(await ask("stop", "demo-gefi", "auditor")), "ok");
  assert.equal(x.w.ledger.releaseStatus(digest(m.plan)).state, "open");
  assert.equal(why(await ask("stop")), "ok");
  assert.notEqual(why(await x.step(m)), "ok");
});

test("an analytics query is sent only for the one resource that was asked for", async (t) => {
  const { x } = start(t, caller("full", OPERATIONS, true));
  const { account, resource, ref } = x.worker();
  const row = { sum: { requests: 5, errors: 0, subrequests: 0 }, avg: { sampleInterval: 1 }, quantiles: { cpuTimeP50: 1, cpuTimeP99: 2 }, dimensions: { datetime: window.start, status: "success" } };
  const theirs = x.worker("worker-a", "demo-two");
  let reached = 0;
  x.cloud.fault = (r) => (r.audience === "graphql" ? (reached++, respond(200, JSON.stringify({ data: { viewer: { accounts: [{ workersInvocationsAdaptive: [row] }] } }, errors: null }))) : undefined);
  const handlers = createHandlers({ fail: (r) => new ConnectorError(r), checks: new Map() });
  const ask = () => x.call("cf_metrics", { refs: [ref], metric: "requests", window, bucketSeconds: 3600, page }, x.context(), { ...x.ports, handlers });
  assert.equal(why(await ask()), "ok");
  assert.equal(reached, 1);

  const sent = x.cloud.requests.at(-1)!;
  const body = JSON.parse(Buffer.from(sent.body!).toString()) as { query: string; variables: Record<string, unknown> };
  const other = (more: { query?: unknown; variables?: object }): ProviderRequest => ({ ...sent, body: Buffer.from(JSON.stringify({ ...body, ...more })) });
  assert.ok(asksOnlyFor(sent, account, null, resource.id));
  const q = body.query;
  const bad: Record<string, ProviderRequest> = {
    "another account": other({ variables: { ...body.variables, tag: "b".repeat(32) } }),
    "another Worker": other({ variables: { ...body.variables, scriptName: theirs.resource.id } }),
    "no Worker": other({ variables: { ...body.variables, scriptName: undefined } }),
    "a value in the text": other({ query: q.replace("scriptName: $scriptName", 'scriptName: "x"') }),
    "no filter": other({ query: q.replace("scriptName: $scriptName, ", "") }),
    "two accounts": other({ query: q.replace("viewer {", "viewer { more: accounts(filter: { accountTag: $tag }) { x }") }),
    "a second dataset without the filter": other({ query: q.replace("workersInvocationsAdaptive(", "d1AnalyticsAdaptiveGroups(limit: $limit) { sum { rowsRead } } workersInvocationsAdaptive(") }),
    "a fragment": other({ query: `${q} fragment f on x { y }`.replace("sum {", "...f sum {") }),
    "a mutation": other({ query: q.replace("query ", "mutation ") }),
    "a comment": other({ query: `${q} # x` }),
    "more fields": { ...sent, body: Buffer.from(JSON.stringify({ ...body, operationName: "x" })) },
    "a list": { ...sent, body: Buffer.from("[]") },
    "null": { ...sent, body: Buffer.from("null") },
    "no JSON": { ...sent, body: Buffer.from("{") },
    "nothing": { ...sent, body: null },
    "another address": { ...sent, url: `${sent.url}?x=1` },
  };
  for (const [name, request] of Object.entries(bad)) assert.equal(asksOnlyFor(request, account, null, resource.id), false, name);
});

test("a stored snapshot is judged for its own project only, and gaps stay visible", async (t) => {
  const x = new Releases([releaseProfile("demo-gefi", "dev", caller("full", OPERATIONS, true)), releaseProfile("demo-two", "dev", caller("full", OPERATIONS, true))]);
  t.after(x.close);
  const store = new Map<string, unknown>();
  const put = (o: unknown): string => { const d = digest(o as Json); store.set(d, o); return d; };
  const documents = (project: string) => {
    const profile = x.w.profile(project);
    const refs = Object.fromEntries(x.w.references.all(profile).map((r) => [r.type === "scope" ? r.alias : r.resource.alias, r.ref]));
    return { sections: good(refs), expected: expectation(refs), snapshot: { contract: "gefi.cloudflare.posture-snapshot.v2", project, environment: "dev", profile_digest: digest(profile), taken_at: stamp(NOW) } };
  };
  const authority = new ConnectorAuthority({ ledger: x.w.ledger, references: x.w.references, credentials: x.w.credentials, clock: x.w.clock, operations: a.OPERATIONS, approvalSubjectDigest: a.approvalSubjectDigest, posture: { get: async (_c, d) => store.get(d) ?? null } });
  assert.ok(!("cf_assess" in x.authority.handlers) && "cf_assess" in authority.handlers);
  const ports: Ports = { ...authority.ports, transport: x.ports.transport!, handlers: authority.handlers };
  const ask = (snapshotDigest: string, ruleSetDigest: string, project = "demo-gefi", who = "full", limit = 20, cursor?: string) =>
    x.call("cf_assess", { snapshotDigest, ruleSetDigest, page: { limit, ...(cursor ? { cursor } : {}) } }, a.createHostContext(authority.contextFor({ kind: "agent", id: `${project}-${who}` }, "task-one", "session-one", project, "dev")), ports);

  const mine = documents("demo-gefi");
  mine.sections.dns.items[0]!.proxied = false;
  mine.sections.storage.items[0]!.dev_url = true;
  mine.sections.api_shield = { coverage: "unentitled", items: [] };
  const snapshot = put({ ...mine.snapshot, sections: mine.sections });
  const rules = put(mine.expected);
  const r = await ask(snapshot, rules);
  assert.equal(r.status, "partial", JSON.stringify(r));
  assert.ok(r.status === "partial");
  assert.deepEqual(r.coverage.gaps, ["not_assessed_api_shield"]);
  const findings = (r.data as { findings: { severity: string; ref: string; evidence: string[]; fix: string }[] }).findings;
  assert.deepEqual(findings.map((f) => f.severity), ["critical", "high", "high"], "the worst first");
  assert.ok(findings.every((f) => f.evidence.length > 0 && f.fix.includes("First: ") && f.ref.startsWith("ref_")));
  const first = await ask(snapshot, rules, "demo-gefi", "full", 1);
  assert.ok(first.status === "partial" && first.coverage.nextCursor !== null);
  const second = await ask(snapshot, rules, "demo-gefi", "full", 1, first.coverage.nextCursor!);
  assert.deepEqual((second as { data: unknown }).data, { findings: [findings[1]] });

  assert.notEqual(why(await ask(snapshot, rules, "demo-gefi", "agent")), "partial", "no sensitive reads");
  assert.equal((await ask(snapshot, rules, "demo-two")).status, "error", "a snapshot of another project");
  assert.equal((await ask(D, rules)).status, "error");
  assert.equal((await ask(snapshot, D)).status, "error");
  store.set(rules, { ...mine.expected, exceptions: [{ rule: "dns-exposure", ref: null, subject: "x", approved_by: "someone", reason: "Added later", expires_at: stamp(NOW + 60) }] });
  assert.equal((await ask(snapshot, rules)).status, "error", "the store gave other rules than the ones asked for");
  store.set(rules, mine.expected);
  store.set(snapshot, { ...mine.snapshot, sections: documents("demo-gefi").sections });
  assert.equal((await ask(snapshot, rules)).status, "error", "the store gave something else than what was asked for");
  assert.equal(x.cloud.requests.length, 0);
});
