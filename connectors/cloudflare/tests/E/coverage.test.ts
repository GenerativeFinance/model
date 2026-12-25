import assert from "node:assert/strict";
import { test } from "node:test";
import type { Result } from "../../contracts/v1/index.ts";
import type { ToolCall } from "../../contracts/v1/tools.ts";
import { OPERATIONS } from "../../registry/registry.ts";
import { DAY, HOUR, SignalError } from "../../metrics/basics.ts";
import { createHandlers } from "../../metrics/connector.ts";
import { coverageOf, coverageOfResult, coverageRefused } from "../../metrics/coverage.ts";
import { MonitoringGrants, monitoringNeed, type MonitoringGrant, type Signal } from "../../metrics/grants.ts";
import type { Grant, Scope } from "../../metrics/scope.ts";
import { collectTimeline } from "../../events/index.ts";
import { observe, watchable } from "../../incident/observe.ts";
import { LIMIT, REGIONS, look } from "./evaluate.ts";
import { NOW, World, scope, type CaseSpec } from "./world.ts";

const page = { limit: 100 };
const call = (tool: string, input: object): ToolCall => ({ tool, input } as unknown as ToolCall);
const calm: CaseSpec = { id: "calm", category: "quiet", seed: 5, traffic: 20_000, sample: 1, faults: [] };

test("each monitoring call has a named signal from the register, and the rest cannot be granted", () => {
  const need = (tool: string, input: object, kind: never): unknown => { const n = monitoringNeed(call(tool, input), kind); return n && [n.signals.join("+"), n.privilege]; };
  assert.deepEqual([
    need("cf_metrics", { refs: ["a"], metric: "requests" }, "worker" as never), need("cf_metrics", { refs: ["a"], metric: "queueDepth" }, "queue" as never), need("cf_events", { ref: "z", category: "security" }, "zone" as never),
  ], [["analytics", "R"], ["queue", "R"], ["security", "S"]]);
  for (const [tool, input, kind] of [["cf_metrics", { refs: ["a"], metric: "requests" }, "zone"], ["cf_events", { ref: "a", category: "nothing" }, "worker"], ["cf_events", { ref: "a", category: "log" }, "worker"], ["cf_deploy", {}, "worker"], ["cf_cost", { accountRef: "a" }, "account"]] as const) assert.equal(need(tool, input, kind as never), null);
  for (const metric of ["requests", "errors", "cpu", "status", "dbErrors", "queueDepth"]) for (const kind of ["worker", "queue", "d1_database", "zone"]) for (const id of monitoringNeed(call("cf_metrics", { refs: ["a"], metric }), kind as never)?.operations ?? []) assert.ok(OPERATIONS.has(id), id);
});

test("grants are for one resource and one signal, run out, and can be withdrawn", () => {
  const grant = (change: Partial<MonitoringGrant> = {}): MonitoringGrant => ({ project: "p", env: "dev", ref: "ref-a", signals: ["analytics"], decision: "d1", expiresAt: 100, ...change });
  const grants = new MonitoringGrants([grant(), grant({ ref: "ref-b", decision: "d2" })]);
  const ask = (project: string, env: string, ref: string, signal: Signal, now = 50): string => grants.ask(project, env, ref, signal, now);
  assert.deepEqual([ask("p", "dev", "ref-a", "analytics"), ask("p", "dev", "ref-a", "audit"), ask("p", "prod", "ref-a", "analytics"), ask("q", "dev", "ref-a", "analytics"), ask("p", "dev", "ref-c", "analytics"), ask("p", "dev", "ref-a", "analytics", 100)],
    ["granted", "not_granted", "not_granted", "not_granted", "not_granted", "expired"]);
  grants.withdraw("d1");
  assert.deepEqual([ask("p", "dev", "ref-a", "analytics"), ask("p", "dev", "ref-b", "analytics")], ["withdrawn", "granted"]);
  for (const bad of [[grant(), grant()], [grant({ signals: [] })], [grant({ signals: ["everything" as Signal] })], [grant({ signals: ["analytics", "everything" as Signal] })], [grant({ decision: "" })], [grant({ expiresAt: Number.NaN })]]) assert.throws(() => new MonitoringGrants(bad), SignalError);
});

test("through the connector, a missing grant costs no provider call", async () => {
  const api = await import("../../index.ts"), errors = await import("../../contracts/v1/errors.ts"), kit = await import("../../testing.ts");
  const transport = new kit.MockTransport(() => kit.respond(200, JSON.stringify({ data: { viewer: { accounts: [{ workersInvocationsAdaptive: [] }] } }, errors: null })));
  const start = Date.parse("2026-01-01T00:00:00Z");
  const ask = async (grants: readonly MonitoringGrant[], prepare: (g: MonitoringGrants) => void = () => undefined): Promise<string> => {
    const book = new MonitoringGrants(grants);
    prepare(book);
    const handlers = createHandlers({ fail: (r) => new errors.ConnectorError(r), checks: new Map(), monitoring: (p, e, r, s) => book.ask(p, e, r, s, start) });
    const result = await api.createConnector({ clock: new kit.ManualClock(1_000) }).invoke(kit.demoContext(), { tool: "cf_metrics", input: { ...kit.common(), refs: ["ref-a"], metric: "requests", window: { start: "2025-12-31T23:00:00Z", end: "2026-01-01T00:00:00Z" }, bucketSeconds: 300, page } }, kit.demoPorts(transport, { handlers }));
    return result.status === "error" ? result.error.reason : result.status;
  };
  const context = kit.demoContext(), grant: MonitoringGrant = { project: context.project, env: "dev", ref: "ref-a", signals: ["analytics"], decision: "d1", expiresAt: start + DAY };
  assert.deepEqual([await ask([]), await ask([{ ...grant, signals: ["queue"] }]), await ask([{ ...grant, expiresAt: start }]), await ask([grant], (g) => { g.withdraw("d1"); })], ["capability_missing", "capability_missing", "scope_revoked", "scope_revoked"]);
  assert.equal(transport.requests.length, 0);
  assert.notEqual(await ask([grant]), "capability_missing");
  assert.equal(transport.requests.length, 1);
});

const only = (refs: Readonly<Record<string, readonly Grant[]>>): Scope => ({ ...scope(), signals: new Map(Object.entries(refs).map(([ref, list]) => [ref, new Set(list)])) });

test("a service without a grant is left out before any read and is not healthy", async () => {
  const world = new World(calm), narrow = only({ "worker-c": ["analytics", "deployments", "logs", "audit"], "queue-a": ["queues"] });
  const { specs, refused } = watchable(narrow, world.specs());
  assert.deepEqual(refused, ["worker-a", "worker-b"]);
  await assert.rejects(observe(narrow, world.specs(), world, world.clock, { ...LIMIT, deadline: NOW + 30_000 }, REGIONS), SignalError);
  assert.equal(world.calls, 0);
  const snapshot = await observe(narrow, specs, world, world.clock, { ...LIMIT, deadline: NOW + 30_000 }, REGIONS);
  assert.equal(snapshot.services.has("worker-a"), false);
  assert.ok(snapshot.timeline.gaps.some((g) => g.category === "log" && g.reason === "denied"));
  assert.deepEqual([coverageRefused("worker-a").state, coverageRefused("worker-a").healthClaim], ["none", "not_supported"]);
});

test("rows about a service without the log grant are dropped, and the gap says so", async () => {
  const world = new World({ ...calm, faults: [{ kind: "release", ref: "worker-a", ago: 40 }, { kind: "release", ref: "worker-c", ago: 40 }] });
  const timeline = await collectTimeline(only({ "worker-c": ["logs"], "worker-a": ["deployments"] }), { from: NOW - 2 * HOUR, to: NOW }, world.events, NOW, REGIONS);
  const logs = timeline.entries.filter((e) => e.category === "log");
  assert.ok(logs.length > 0 && logs.every((e) => e.ref === "worker-c"));
  assert.ok(timeline.entries.filter((e) => e.category === "deployment").every((e) => e.ref === "worker-a"));
  assert.ok(timeline.gaps.some((g) => g.category === "log" && g.reason === "denied"));
});

test("coverage names what is missing, late, partial, sampled or old", async () => {
  const read = async (change: Partial<CaseSpec>, later = 0) => { const s = await look(new World({ ...calm, ...change })); return (ref: string) => { const f = s.services.get(ref); assert.ok(f); return coverageOf(f, s.timeline, s.at + later); }; };
  const well = (await read({}))("worker-c");
  assert.equal(well.healthClaim, "supported");
  const old = (await read({}, HOUR))("worker-c");
  assert.ok(old.healthClaim === "not_supported" && old.notes.some((n) => n.indicator === "stale_state"));
  const late = (await read({ faults: [{ kind: "delay", ref: "worker-c", ago: 60 }] }))("worker-c");
  assert.ok(late.healthClaim === "not_supported" && late.notes.some((n) => n.indicator === "delayed" && n.signal === "requests"));
  const blind = (await read({ missing: ["probe", "logs", "deployments", "usage"] }))("worker-c");
  assert.equal(blind.healthClaim, "not_supported");
  const kinds = new Set(blind.notes.map((n) => `${n.signal}:${n.indicator}`));
  for (const wanted of ["probe:missing_telemetry", "log:dataset_unavailable", "deployments:dataset_unavailable", "usage:missing_telemetry"]) assert.ok(kinds.has(wanted), `${wanted} in ${[...kinds].join()}`);
  assert.ok((await read({ sample: 10 }))("worker-c").notes.some((n) => n.indicator === "sampled" && n.detail === "estimate"));
  assert.equal((await read({ faults: [{ kind: "dependency", ref: "store-a", ago: 40 }] }))("store-a").healthClaim, "not_supported");
});

test("an error, a gap that nobody knows and plain numbers never support a health claim", () => {
  const at = Date.parse("2026-01-01T00:00:00Z");
  const base = { tool: "cf_health", status: "ok", observedAt: "2026-01-01T00:00:00Z", coverage: { complete: true, gaps: [], nextCursor: null }, data: { state: "healthy", reasons: [], freshness: "2026-01-01T00:00:00Z" } };
  const claim = (change: object, later = 0) => coverageOfResult({ ...base, ...change } as unknown as Result, "ref-a", at + later, HOUR);
  assert.deepEqual([claim({}).healthClaim, claim({}).state], ["supported", "sufficient"]);
  const failed = (code: string, reason: string) => claim({ status: "error", error: { code, reason } });
  assert.deepEqual([failed("denied", "capability_missing").notes[0]?.indicator, failed("unavailable", "provider_unavailable").notes[0]?.indicator, failed("timeout", "x").state], ["not_authorized", "dataset_unavailable", "none"]);
  for (const c of [
    failed("denied", "x"), claim({}, 2 * HOUR), claim({}, -HOUR), claim({ coverage: { complete: false, gaps: ["something_new"], nextCursor: null } }), claim({ coverage: { complete: false, gaps: [], nextCursor: null } }),
    claim({ coverage: { complete: true, gaps: [], nextCursor: "next" } }), claim({ data: { ...base.data, freshness: null } }), claim({ data: { ...base.data, state: "unknown" } }), claim({ data: { ...base.data, state: "unhealthy" } }),
    claim({ tool: "cf_metrics", data: { samples: [] } }), claim({ observedAt: "never" }),
  ]) assert.equal(c.healthClaim, "not_supported");
  assert.equal(claim({ coverage: { complete: false, gaps: ["sampling_unknown"], nextCursor: null } }).notes[0]?.indicator, "sampled");
});

test("one doubt about the measurements is enough to withhold a health claim", async () => {
  const s = await look(new World(calm)), facts = s.services.get("worker-c"), store = s.services.get("store-a");
  assert.ok(facts?.requests && facts.errors && store);
  const requests = facts.requests, claim = (change: object, at = s.at, timeline = s.timeline): string => { const c = coverageOf({ ...facts, ...change }, timeline, at); return `${c.healthClaim}:${c.notes.map((n) => `${n.signal}/${n.indicator}/${n.detail}`).join()}`; };
  const quiet = { ...s.timeline, gaps: [] };
  assert.equal(claim({}, s.at, quiet), "supported:");
  const cases: [object, string][] = [
    [{ requests: null }, "not_supported:requests/missing_telemetry/not_read"], [{ requests: { ...requests, state: "unavailable", reason: "not_reported" } }, "not_supported:requests/missing_telemetry/not_reported"],
    [{ errors: { ...facts.errors, state: "unavailable", reason: "permission" } }, "not_supported:errors/dataset_unavailable/permission"], [{ requests: { ...requests, sampling: "unknown" } }, "not_supported:requests/sampled/sampling_unknown"],
    [{ requests: { ...requests, sampling: "sampled" } }, "supported:requests/sampled/estimate"], [{ requests: { ...requests, state: "partial" } }, "supported:requests/partial/buckets_missing"],
    [{ requests: { ...requests, newest: null } }, "not_supported:requests/delayed/newest_value_is_old"], [{ queue: { ref: "q", observedAt: 0, unavailable: "budget" } }, "not_supported:queue/dataset_unavailable/budget"],
    [{ deployment: { ref: "q", observedAt: 0, unavailable: "budget" } }, "supported:deployments/dataset_unavailable/budget"], [{ deployment: null }, "supported:"], [{ usageAnomalies: null }, "supported:usage/missing_telemetry/not_read"],
  ];
  for (const [change, wanted] of cases) assert.equal(claim(change, s.at, quiet), wanted);
  assert.ok(claim({}, s.at + HOUR, quiet).includes("verdict/stale_state/too_old") && claim({}, s.at - HOUR, quiet).startsWith("not_supported:verdict/stale_state/from_the_future"));
  assert.deepEqual([coverageOf(store, quiet, s.at).healthClaim, coverageOf(store, quiet, s.at + HOUR).healthClaim], ["supported", "not_supported"]);
});
