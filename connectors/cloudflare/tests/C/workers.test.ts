/** #66: Workers, Pages, versions, deployments, builds, routes and source. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { sha256 } from "../../inventory/canonical.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { servingOf } from "../../inventory/serving.ts";
import type { RestrictedArtifacts } from "../../inventory/ports.ts";
import { parseBundle, MAX_BUNDLE_BYTES } from "../../workers/read/source.ts";
import { ACCOUNT_A, ACCOUNT_B, CANARY, COMMIT, demoCloud, fail, find, fullApprovals, scan, scopeA, ZONE_A, type Json } from "./cloud.ts";

const rows = (id: "workers.versions" | "workers.deployments" | "workers.settings", cloud = demoCloud()): Json[] => cloud.rows(id, ACCOUNT_A, "worker-a");

test("a route can be traced to its versions and build, with the traffic split", async () => {
  const { snapshot } = await scan();
  const graph = new ResourceGraph(snapshot);
  const route = find(snapshot, "route");
  const [worker] = graph.neighbours(route.ref, "out", "routes_to");
  const [deployment] = graph.neighbours(worker!.ref, "out", "serves_via");
  const split = graph.edges(deployment!.ref, "out", "activates").map((edge) => [graph.node(edge.to)?.label, edge.attrs["percentage"]]).sort();
  assert.deepEqual(split, [["v1", 10], ["v2", 90]]);
  const [build] = graph.neighbours(find(snapshot, "version", "v2").ref, "out", "built_from");
  assert.equal(build?.attrs["commit"], COMMIT);
});

test("a missing link is named instead of guessed", async (t) => {
  const missing = async (change: (cloud: ReturnType<typeof demoCloud>) => void): Promise<{ codes: string[]; edges: string[] }> => {
    const cloud = demoCloud();
    change(cloud);
    const { snapshot } = await scan({ cloud });
    return { codes: snapshot.gaps.map((gap) => `${gap.code}:${gap.kind}`), edges: snapshot.edges.map((edge) => edge.kind) };
  };
  await t.test("a version without a commit has no build", async () => {
    const result = await missing((cloud) => { for (const row of cloud.rows("workers.versions", ACCOUNT_A, "worker-a")) delete row["annotations"]; });
    assert.ok(result.codes.includes("link_missing:build") && !result.edges.includes("built_from"));
  });
  await t.test("two builds of one commit are ambiguous", async () => {
    const result = await missing((cloud) => { const builds = cloud.rows("builds.list", ACCOUNT_A, cloud.rows("workers.list", ACCOUNT_A)[0]!["tag"] as string); builds.push({ ...builds[0], build_uuid: "build-3" }); });
    assert.ok(result.codes.includes("ambiguous_name:build") && !result.edges.includes("built_from"));
  });
  await t.test("a failed build is not the source of a version", async () => {
    const result = await missing((cloud) => { cloud.rows("builds.list", ACCOUNT_A, cloud.rows("workers.list", ACCOUNT_A)[0]!["tag"] as string)[0]!["build_outcome"] = "fail"; });
    assert.ok(!result.edges.includes("built_from"));
  });
  await t.test("two deployments with the same time leave the active one open", async () => {
    const result = await missing((cloud) => { for (const row of cloud.rows("workers.deployments", ACCOUNT_A, "worker-a")) row["created_on"] = "2026-01-01T00:00:00Z"; cloud.list("pages.projects", ACCOUNT_A, []); });
    assert.ok(result.codes.includes("link_missing:deployment") && !result.edges.includes("serves_via"));
  });
  await t.test("a partly read deployment list never names the active one", async () => {
    const result = await missing((cloud) => { cloud.pageSize = 1; cloud.list("pages.projects", ACCOUNT_A, []); cloud.fault = ({ operation, query }) => (operation === "workers.deployments" && query["page"] === 2 ? fail("timeout") : undefined); });
    assert.ok(result.codes.includes("timeout:deployment") && !result.edges.includes("serves_via"));
  });
  await t.test("a split that does not add up", async () => {
    const result = await missing((cloud) => { cloud.rows("workers.deployments", ACCOUNT_A, "worker-a")[0]!["versions"] = [{ version_id: "ver-2", percentage: 40 }]; });
    assert.ok(result.codes.includes("malformed:deployment"));
  });
  await t.test("a deleted Worker behind a route", async () => {
    const result = await missing((cloud) => cloud.list("workers.routes", ZONE_A, [{ id: "r", pattern: "x.demo.example/*", script: "gone" }]));
    assert.ok(result.codes.includes("dangling_reference:worker"));
  });
});

test("invalid percentages and duplicate versions never become active traffic", async () => {
  const pair = (first: unknown, second: unknown, secondId = "ver-2"): unknown[] => [
    { version_id: "ver-1", percentage: first }, { version_id: secondId, percentage: second },
  ];
  for (const split of [pair(100, null), pair(101, -1), pair(50, 50, "ver-1"), [...pair(50, 50), null], pair(45.25, 54.75)]) {
    const cloud = demoCloud();
    const latest = rows("workers.deployments", cloud).find((row) => Array.isArray(row["versions"]) && row["versions"].length === 2)!;
    latest["versions"] = split;
    const { snapshot } = await scan({ cloud });
    const graph = new ResourceGraph(snapshot);
    const worker = find(snapshot, "worker");
    const [active] = graph.neighbours(worker.ref, "out", "serves_via");
    const invalid = split[0] === null || (split[0] as Json)["percentage"] !== 45.25;
    assert.equal(snapshot.gaps.some((gap) => gap.subject === active?.ref && gap.code === "malformed"), invalid);
    assert.deepEqual(servingOf(graph, worker.ref).active.map((item) => item.percentage), invalid ? [] : [54.75, 45.25]);
  }
});

test("historic snapshots cannot coerce a recorded traffic share into a number", async () => {
  const { snapshot } = await scan();
  const worker = find(snapshot, "worker");
  const original = new ResourceGraph(snapshot);
  const [deployment] = original.neighbours(worker.ref, "out", "serves_via");
  assert.equal(servingOf(original, worker.ref).active.length, 2);
  const edges = snapshot.edges.map((edge) => edge.from === deployment?.ref && edge.kind === "activates"
    ? { ...edge, attrs: { ...edge.attrs, percentage: String(edge.attrs["percentage"]) } } : edge);
  const serving = servingOf(new ResourceGraph({ ...snapshot, edges }), worker.ref);
  assert.deepEqual(serving.active, []);
  assert.deepEqual(serving.doubts, ["active_version_unknown"]);
});

test("a preview build never becomes the production deployment of a Pages project", async () => {
  const cloud = demoCloud();
  const { snapshot } = await scan({ cloud });
  const graph = new ResourceGraph(snapshot);
  assert.deepEqual(graph.neighbours(find(snapshot, "pages_project").ref, "out", "serves_via").map((node) => node.attrs["environment"]), ["production"]);
  delete cloud.rows("pages.projects", ACCOUNT_A)[0]!["canonical_deployment"];
  const { snapshot: without } = await scan({ cloud });
  assert.equal(new ResourceGraph(without).neighbours(find(without, "pages_project").ref, "out", "serves_via").length, 0);
});

test("binding values and unknown binding types are never copied", async () => {
  const cloud = demoCloud();
  rows("workers.settings", cloud).push({ type: "json", name: "CONFIG", json: { key: CANARY } }, { type: `new_${CANARY}`, name: "NEW", value: CANARY }, { type: "hyperdrive", name: "PG", id: CANARY });
  const { snapshot } = await scan({ cloud });
  assert.ok(!JSON.stringify(snapshot).includes(CANARY));
  assert.equal(find(snapshot, "binding", "NEW").attrs["type"], "unknown");
  assert.ok(snapshot.gaps.some((gap) => gap.code === "unknown_type" && gap.subject === find(snapshot, "binding", "NEW").ref));
  assert.ok(snapshot.gaps.some((gap) => gap.code === "unsupported" && gap.subject === find(snapshot, "binding", "PG").ref));
});

test("a domain in a zone that was not granted is withheld", async () => {
  const cloud = demoCloud();
  cloud.rows("workers.domains", ACCOUNT_A).push({ id: "dom-2", hostname: `${CANARY}.example`, zone_id: ACCOUNT_B, service: "worker-a" });
  const { snapshot, withheld } = await scan({ cloud });
  // Nothing in the snapshot depends on it, not even a count. Only the operator's notes do.
  assert.equal(snapshot.contentDigest, (await scan()).snapshot.contentDigest);
  assert.equal(withheld, 1);
});

const bundle = (parts: readonly (readonly [name: string, body: string])[], boundary = "sim"): Uint8Array =>
  Buffer.from(`${parts.map(([name, body]) => `--${boundary}\r\nContent-Disposition: form-data; name="${name}"; filename="${name}"\r\nContent-Type: application/javascript+module\r\n\r\n${body}\r\n`).join("")}--${boundary}--\r\n`);
const TYPE = "multipart/form-data; boundary=sim";

test("source is compared by digest and stays in the restricted store", async () => {
  const code = `export default { key: "${CANARY}" }`;
  const bytes = bundle([["index.js", code]]);
  const cloud = demoCloud().item("workers.source", ACCOUNT_A, { content_type: TYPE, bytes }, "worker-a");
  const stored = new Map<string, Uint8Array>();
  const artifacts: RestrictedArtifacts = { put: (digest, value) => void stored.set(digest, value) };
  const workers = (digest: string) => ({ source: { artifacts, expectations: { "worker-a": { modules: { "index.js": digest } } } } });
  const scope = scopeA({ approvals: fullApprovals });
  const { snapshot } = await scan({ cloud, scope, workers: workers(sha256(code)) });
  assert.equal(find(snapshot, "worker").attrs["source_match"], "match");
  assert.deepEqual([...stored.keys()], [sha256(bytes)]);
  assert.ok(!JSON.stringify(snapshot).includes(CANARY));
  const { snapshot: other } = await scan({ cloud, scope, workers: workers(sha256("something else")) });
  assert.equal(find(other, "worker").attrs["source_match"], "differs");

  const refused = demoCloud();
  const { snapshot: denied } = await scan({ cloud: refused, workers: workers(sha256(code)) });
  assert.ok(!refused.calls.some((call) => call.operation === "workers.source"));
  assert.equal(find(denied, "worker").attrs["source_match"], undefined);
  assert.ok(denied.gaps.some((gap) => gap.code === "approval_required" && gap.operation === "workers.source"));
});

test("the multipart reader is strict and bounded", () => {
  assert.deepEqual(parseBundle(TYPE, bundle([["a.js", "1"], ["b.wasm", "\r\n--other"]])).map((part) => [part.name, Buffer.from(part.bytes).toString()]), [["a.js", "1"], ["b.wasm", "\r\n--other"]]);
  assert.equal(parseBundle("application/javascript", Buffer.from("x"))[0]?.name, "main");
  const good = Buffer.from(bundle([["a.js", "1"]]));
  for (const [type, bytes] of [
    ["multipart/form-data", good],
    [TYPE, good.subarray(0, good.length - 10)],
    [TYPE, Buffer.concat([Buffer.from("junk"), good])],
    [TYPE, bundle([["a.js", "1"], ["a.js", "2"]])],
    [TYPE, bundle(Array.from({ length: 513 }, (_, index) => [`m${index}`, ""] as const))],
    [TYPE, Buffer.from("--sim\r\nX: y\r\n\r\nbody\r\n--sim--")],
    [TYPE, new Uint8Array(MAX_BUNDLE_BYTES + 1)],
  ] as const) assert.throws(() => parseBundle(type, bytes), { code: "invalid" });
});
