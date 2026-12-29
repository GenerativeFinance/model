/** `cf_worker_source` through Session A's connector and Session B's policy. integration: mock */
import assert from "node:assert/strict";
import { test } from "node:test";
import { ConnectorError, createConnector, createHostContext, OPERATIONS, approvalSubjectDigest, type Answer, type Ports, type Reason, type Result } from "../../index.ts";
import { ACCOUNT_ID, common, demoContext, demoPorts, ManualClock, MemoryJournal, MockTransport, respond, ZONE_ID } from "../../testing.ts";
import { sha256 } from "../../inventory/canonical.ts";
import type { Scope } from "../../inventory/scope.ts";
import type { Snapshot } from "../../inventory/snapshot.ts";
import { ConnectorAuthority } from "../../policy/connector.ts";
import { moduleSetDigest, workerSourceHandler, type ReviewedBuild } from "../../workers/read/index.ts";
import { profileOf, World } from "../B/world.ts";
import { CANARY, COMMIT, fail, FakeCloud, find, fullApprovals, scan, scopeA } from "./cloud.ts";
import type { RestrictedArtifacts } from "../../inventory/ports.ts";

const INDEX = `export default { secret: "${CANARY}" }`;
const LIB = "export const one = 1;";
const BUILD: ReviewedBuild = { modules: { "index.js": sha256(INDEX), "lib/one.js": sha256(LIB) }, commit: COMMIT };
const REVISION = moduleSetDigest(BUILD.modules);
const parts = (modules: readonly (readonly [string, string])[], boundary = "b1") => ({
  type: `multipart/form-data; boundary=${boundary}`,
  body: `${modules.map(([name, body]) => `--${boundary}\r\nContent-Disposition: form-data; name="${name}"\r\nContent-Type: application/javascript+module\r\n\r\n${body}\r\n`).join("")}--${boundary}--\r\n`,
});
const GOOD = parts([["index.js", INDEX], ["lib/one.js", LIB]]);

const scope: Scope = { ...scopeA(), accounts: [{ alias: "acct-a", id: ACCOUNT_ID, env: "dev", isolation: "dedicated", zones: [{ alias: "zone-a", id: ZONE_ID }] }] };
/** One version, active for everyone, built from one commit. */
function cloudWith(split: readonly (readonly [string, number])[], commit = COMMIT): FakeCloud {
  return new FakeCloud()
    .list("workers.list", ACCOUNT_ID, [{ id: "worker-a", tag: "t1" }]).list("workers.settings", ACCOUNT_ID, [], "worker-a")
    .list("workers.versions", ACCOUNT_ID, [{ id: "v2", number: 2, annotations: { "workers/commit_hash": commit } }, { id: "v1", number: 1 }], "worker-a")
    .list("workers.deployments", ACCOUNT_ID, [{ id: "d1", created_on: "2026-01-01T00:00:00Z", versions: split.map(([version_id, percentage]) => ({ version_id, percentage })) }], "worker-a");
}
const serving = async (split: readonly (readonly [string, number])[] = [["v2", 100]], commit = COMMIT): Promise<Snapshot> => (await scan({ cloud: cloudWith(split, commit), scope })).snapshot;

interface Setup { readonly answer?: { type: string; body: string }; readonly snapshot?: Snapshot | null; readonly build?: ReviewedBuild | null; readonly expected?: string; readonly disabled?: boolean }
async function ask(setup: Setup = {}): Promise<{ result: Result; ports: ReturnType<typeof demoPorts>; transport: MockTransport }> {
  const { answer = GOOD, build = BUILD, expected = REVISION } = setup;
  const snapshot = setup.snapshot === undefined ? await serving() : setup.snapshot;
  const transport = new MockTransport(() => respond(200, answer.body, { "content-type": answer.type }));
  const handlers = workerSourceHandler({
    reviewed: () => build, load: () => (snapshot === null ? null : { snapshot, scope }), failure: (reason: Reason) => new ConnectorError(reason), maxAgeMs: 3_600_000,
  });
  const ports = demoPorts(transport, { handlers });
  const result = await createConnector({ clock: new ManualClock(20_000), ...(setup.disabled ? {} : { enabledOperations }) }).invoke(demoContext(), { tool: "cf_worker_source", input: { ...common({ deadlineMs: 30_000 }), ref: "ref-a", expectedRevision: expected } }, ports);
  return { result, ports, transport };
}
const answered = (result: Result): Answer<"cf_worker_source"> => {
  assert.notEqual(result.status, "error", JSON.stringify(result));
  return result as Answer<"cf_worker_source">;
};
/** Session A's register holds this read back until the host turns it on. */
const enabledOperations = ["workers.scripts.content"];
const reasonOf = (result: Result): string => (result.status === "error" ? result.error.reason : result.status);

test("a reviewed build that serves all traffic matches, whatever the boundary and order", async () => {
  for (const answer of [GOOD, parts([["lib/one.js", LIB], ["index.js", INDEX]], "another")]) {
    const { result, transport, ports } = await ask({ answer });
    const { data, status, evidence } = answered(result);
    assert.deepEqual([status, data], ["ok", { contentDigest: REVISION, repoDigest: REVISION, match: true, restrictedArtifact: null }]);
    assert.equal(evidence.length, 1);
    assert.equal(transport.requests.length, 1);
    assert.match(transport.requests[0]!.url, /\/workers\/scripts\/worker-a$/u);
    assert.ok(!JSON.stringify([result, (ports.journal as MemoryJournal).records]).includes(CANARY), "no source in the answer or the audit records");
  }
});

test("a changed, added, missing or renamed module does not match", async () => {
  for (const modules of [[["index.js", `${INDEX} `], ["lib/one.js", LIB]], [["index.js", INDEX], ["lib/one.js", LIB], ["extra.js", ""]], [["index.js", INDEX]], [["main.js", INDEX], ["lib/one.js", LIB]]] as const) {
    const { data } = answered((await ask({ answer: parts(modules) })).result);
    assert.deepEqual([data?.match, data?.repoDigest, data?.contentDigest === REVISION], [false, REVISION, false]);
  }
});

test("a revision nobody reviewed never matches, even when the bytes are the expected ones", async () => {
  const { result } = await ask({ build: null });
  const { data, coverage } = answered(result);
  assert.deepEqual(data, { contentDigest: REVISION, repoDigest: null, match: false, restrictedArtifact: null });
  assert.ok(coverage.gaps.includes("reviewed_build_unknown") && !coverage.complete);
  assert.equal(reasonOf((await ask({ expected: "0".repeat(64) })).result), "dependency_failed", "a record under another revision is refused");
});

test("a script without parts is compared by content with a build of one module", async () => {
  const answer = { type: "application/javascript", body: LIB };
  const one: ReviewedBuild = { modules: { "worker.js": sha256(LIB) }, commit: COMMIT };
  assert.equal(answered((await ask({ answer, build: one, expected: moduleSetDigest(one.modules) })).result).data?.match, true);
  assert.equal(answered((await ask({ answer })).result).data?.match, false);
});

test("the answer says what keeps it from describing the code that users reach", async () => {
  const gaps = async (snapshot: Snapshot | null, build: ReviewedBuild = BUILD): Promise<readonly string[]> => answered((await ask({ snapshot, build })).result).coverage.gaps;
  assert.deepEqual(await gaps(null), ["deployment_not_scanned"]);
  assert.deepEqual(await gaps(await serving([["v2", 90], ["v1", 10]])), ["several_active_versions"]);
  assert.deepEqual(await gaps(await serving([["v2", 100], ["v1", 0]])), []);
  assert.deepEqual(await gaps(await serving([["v1", 100]])), ["active_version_not_newest"]);
  assert.deepEqual(await gaps(await serving([["v9", 100]])), ["versions_not_fully_read"]);
  assert.deepEqual(await gaps(await serving([["v2", 10]])), ["versions_not_fully_read"], "the split does not add up");
  const cut = async (operation: string, edit: (cloud: FakeCloud) => void): Promise<readonly string[]> => {
    const cloud = cloudWith([["v2", 100]]);
    edit(cloud);
    cloud.fault = (call) => (call.operation === operation ? fail("timeout") : undefined);
    return gaps((await scan({ cloud, scope })).snapshot);
  };
  assert.deepEqual(await cut("none", (cloud) => cloud.rows("workers.versions", ACCOUNT_ID, "worker-a").unshift({ number: 3 })), ["versions_not_fully_read"], "a newer version was unreadable");
  assert.deepEqual(await cut("none", (cloud) => { cloud.rows("workers.deployments", ACCOUNT_ID, "worker-a")[0]!["versions"] = [{ version_id: "v2", percentage: 50 }, { percentage: 50 }]; }), ["versions_not_fully_read"], "a share has no version ID");
  assert.deepEqual(await cut("workers.versions", () => undefined), ["versions_not_fully_read"]);
  assert.deepEqual(await gaps(await serving([["v2", 100]], "2".repeat(40))), ["build_commit_differs"]);
  assert.deepEqual(await gaps(await serving(), { ...BUILD, commit: null }), ["build_link_missing"]);
  const { snapshot } = await scan({ cloud: cloudWith([["v2", 100]]), scope: { ...scope, project: "demo-other" } });
  assert.deepEqual(await gaps(snapshot), ["deployment_not_scanned"], "another project's snapshot is not used");
});

test("a damaged download is refused instead of compared", async () => {
  for (const [body, reason] of [
    [GOOD.body.slice(0, -12), "response_interrupted"],
    [parts([["index.js", INDEX], ["index.js", LIB]]).body, "provider_schema_changed"],
    ["--b1--\r\n", "provider_schema_changed"],
  ] as const) assert.equal(reasonOf((await ask({ answer: { type: GOOD.type, body } })).result), reason);
});

test("denied control: the read is off until the host enables it", async () => {
  const { result, transport } = await ask({ disabled: true });
  assert.deepEqual([reasonOf(result), transport.requests.length], ["operation_disabled", 0]);
});

test("denied control: metadata access does not include source, and no request is sent", async (t) => {
  const world = new World([profileOf("demo-gefi"), profileOf("demo-two")]);
  t.after(() => world.close());
  const authority = new ConnectorAuthority({ ledger: world.ledger, references: world.references, credentials: world.credentials, clock: world.clock, operations: OPERATIONS, approvalSubjectDigest });
  const transport = new MockTransport(() => respond(200, GOOD.body, { "content-type": GOOD.type }));
  const handlers = workerSourceHandler({ reviewed: () => BUILD, load: () => null, failure: (reason: Reason) => new ConnectorError(reason), maxAgeMs: 1 });
  const ports: Ports = { ...authority.ports, transport, handlers };
  const clock = { now: () => world.now * 1000, random: () => 0.5, after: (ms: number, run: () => void) => { const timer = setTimeout(run, ms); return () => clearTimeout(timer); } };
  const call = (who: string, ref: string): Promise<Result> => createConnector({ clock, enabledOperations }).invoke(
    createHostContext(authority.contextFor({ kind: "agent", id: `demo-gefi-${who}` }, "task-one", "session-one", "demo-gefi", "dev")),
    { tool: "cf_worker_source", input: { ...common({ profile: "demo-gefi", env: "dev" }), ref, expectedRevision: REVISION } }, ports,
  );
  const own = world.ref("worker-a");
  assert.equal(reasonOf(await call("agent", own)), "capability_missing");
  assert.equal(reasonOf(await call("auditor", world.ref("worker-a", "demo-two"))), "resource_not_assigned");
  assert.equal(reasonOf(await call("auditor", world.ref("queue-a"))), "unsupported_operation");
  assert.equal(transport.requests.length, 0);
  const allowed = answered(await call("auditor", own));
  assert.deepEqual([allowed.data?.match, transport.requests.length], [true, 1]);
});

test("an unchanged Worker keeps its source digest in every scan", async () => {
  const artifacts: RestrictedArtifacts = { put: () => {} };
  const digests = await Promise.all([GOOD, parts([["lib/one.js", LIB], ["index.js", INDEX]], "another")].map(async ({ type, body }) => {
    const cloud = cloudWith([["v2", 100]]).item("workers.source", ACCOUNT_ID, { content_type: type, bytes: Buffer.from(body) }, "worker-a");
    const { snapshot } = await scan({ cloud, scope: { ...scope, approvals: fullApprovals }, workers: { source: { artifacts, expectations: { "worker-a": BUILD } } } });
    const { attrs, revision } = find(snapshot, "worker");
    assert.equal(attrs["source_match"], "match");
    return [attrs["source_digest"], revision];
  }));
  assert.deepEqual(digests[0], digests[1]);
  assert.equal(digests[0]![0], REVISION);
});
