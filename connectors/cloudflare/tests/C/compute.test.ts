/** #68: Vectorize, Workers AI, AI Gateway, Workflows, Containers. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { COMPUTE_FAMILIES, splitImage, type FamilyReport } from "../../compute/read/index.ts";
import { compareSnapshots } from "../../inventory/drift.ts";
import { ACCOUNT_A, CANARY, demoCloud, denyWhen, fail, find, fullApprovals, scan, scopeA, type FakeCloud, type ScanSetup } from "./cloud.ts";

const scope = scopeA({ approvals: fullApprovals });
async function reports(cloud: FakeCloud = demoCloud(), setup: ScanSetup = { scope }): Promise<Record<string, FamilyReport>> {
  const found: Record<string, FamilyReport> = {};
  await scan({ cloud, ...setup, compute: { ...setup.compute, report: (report) => void (found[report.family] = report) } });
  return found;
}
const states = async (cloud?: FakeCloud, setup?: ScanSetup): Promise<Record<string, string>> => Object.fromEntries(Object.entries(await reports(cloud, setup)).map(([family, report]) => [family, report.availability]));

test("all five families report a typed state", async () => {
  assert.deepEqual(await states(), Object.fromEntries(COMPUTE_FAMILIES.map((family) => [family, "present"])));
  const empty = demoCloud().list("vectorize.list", ACCOUNT_A, []).list("ai.models", ACCOUNT_A, []).list("ai_gateway.list", ACCOUNT_A, []).list("workflows.list", ACCOUNT_A, []).list("containers.list", ACCOUNT_A, []);
  assert.deepEqual(await states(empty), Object.fromEntries(COMPUTE_FAMILIES.map((family) => [family, "empty"])));
});

test("missing entitlement, refusal, failure and an unconfirmed permission are told apart", async () => {
  const cloud = demoCloud();
  cloud.fault = ({ operation }) => (operation === "vectorize.list" ? fail("not_entitled") : operation === "ai_gateway.list" ? fail("denied") : operation === "workflows.list" ? fail("unavailable") : undefined);
  assert.deepEqual(await states(cloud, {}), { vectorize: "unsupported", workers_ai: "present", ai_gateway: "denied", workflows: "unknown", containers: "unconfirmed" });
  assert.ok(!cloud.calls.some((call) => call.operation === "containers.list"));
  assert.equal((await states(demoCloud(), { scope, policy: denyWhen((request) => request.operation === "ai.models") }))["workers_ai"], "denied");
});

test("a listed model is an offer and has no relationship to a Worker", async () => {
  const { snapshot } = await scan({ scope });
  const model = find(snapshot, "ai_service", "@cf/demo/model");
  assert.equal(model.attrs["availability"], "listed");
  assert.deepEqual(snapshot.edges.filter((edge) => edge.from === model.ref || edge.to === model.ref).map((edge) => edge.kind), ["owns"]);
});

test("a workflow whose Worker was deleted keeps its record and loses the link", async () => {
  const cloud = demoCloud().list("workflows.list", ACCOUNT_A, [{ id: "wf-1", name: "flow-a", class_name: "Flow", script_name: "worker-a", script_deleted: true }]);
  const { snapshot } = await scan({ cloud });
  assert.equal(find(snapshot, "workflow").attrs["script_deleted"], true);
  assert.ok(!snapshot.edges.some((edge) => edge.kind === "implemented_by" && edge.from === find(snapshot, "workflow").ref));
  assert.deepEqual((await reports(cloud))["workflows"]?.notes, ["flow-a: its Worker was deleted"]);
});

test("a changed container image shows as drift by digest", async () => {
  const { snapshot: before } = await scan({ scope });
  const cloud = demoCloud();
  cloud.rows("containers.list", ACCOUNT_A)[0]!["image"] = `registry.cloudflare.com/${ACCOUNT_A}/runner@sha256:${"e".repeat(64)}`;
  const { snapshot: after } = await scan({ scope, cloud });
  assert.deepEqual(compareSnapshots(before, after).changed.map((change) => change.fields.map((field) => field.field)), [["image_digest"]]);
});

test("image names lose registry, account and tag", () => {
  const digest = `sha256:${"d".repeat(64)}`;
  assert.deepEqual(splitImage(`registry.cloudflare.com/${ACCOUNT_A}/team/app:v1@${digest}`), { repository: "team/app", digest });
  assert.deepEqual(splitImage("localhost:5000/app:latest"), { repository: "app", digest: null });
  assert.deepEqual(splitImage("app@sha256:short"), { repository: "app", digest: null });
  assert.deepEqual(splitImage(null), { repository: null, digest: null });
});

test("residency mismatches, unpinned images and private endpoints are noted without details", async () => {
  const cloud = demoCloud().list("containers.list", ACCOUNT_A, [{ id: "ct-1", name: "runner-a", image: "runner:latest", endpoint: `10.0.0.1/${CANARY}`, constraints: { regions: ["ENAM"] } }, { id: "ct-2", name: "runner-b", image: "runner:latest" }]);
  const found = await reports(cloud, { scope, compute: { residency: { "runner-a": "weur", "runner-b": "weur" } } });
  assert.deepEqual(found["containers"]?.notes, [
    "runner-a: image is not pinned by digest", "runner-a: private endpoint withheld", "runner-a: reported location differs from the declared residency",
    "runner-b: image is not pinned by digest", "runner-b: residency is declared but not reported",
  ]);
  const { snapshot } = await scan({ cloud, scope });
  assert.ok(!JSON.stringify(snapshot).includes(CANARY) && !JSON.stringify(snapshot).includes("10.0.0.1"));
});

test("no data-plane, start or paid operation is ever called", async () => {
  const cloud = demoCloud();
  await scan({ cloud, scope });
  const compute = cloud.calls.map((call) => call.operation).filter((id) => /^(?:vectorize|ai|ai_gateway|workflows|containers)\./u.test(id));
  assert.deepEqual([...new Set(compute)].sort(), ["ai.models", "ai_gateway.list", "containers.list", "vectorize.list", "workflows.list"]);
});
