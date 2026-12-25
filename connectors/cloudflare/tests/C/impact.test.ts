/** Work package 5: engineering questions answered from the graph alone. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { ResourceGraph } from "../../inventory/graph.ts";
import { affectedBy, configurationsForMigration, dependentsOf, missingEvidence, queuesMissingConsumers, routesReaching, workersDependingOn, type Answer } from "../../inventory/impact.ts";
import { sealSnapshot, type Snapshot } from "../../inventory/snapshot.ts";
import { ACCOUNT_A, demoCloud, fail, fakeId, find, fullApprovals, scan, scopeA } from "./cloud.ts";

const scope = scopeA({ approvals: fullApprovals });
const names = (answer: Answer): string[] => answer.items.map((item) => `${item.resource.kind}:${item.resource.label}`);
const graphOf = async (cloud = demoCloud()): Promise<{ graph: ResourceGraph; snapshot: Snapshot }> => {
  const { snapshot } = await scan({ scope, cloud });
  return { graph: new ResourceGraph(snapshot), snapshot };
};

test("which Workers depend on this D1 database", async () => {
  const cloud = demoCloud();
  cloud.rows("workers.list", ACCOUNT_A).push({ id: "front" }, { id: "bystander" });
  cloud.list("workers.settings", ACCOUNT_A, [{ type: "service", name: "API", service: "worker-a" }], "front");
  const { graph, snapshot } = await graphOf(cloud);
  const answer = workersDependingOn(graph, find(snapshot, "d1_database").ref);
  assert.equal(answer.status, "complete");
  assert.deepEqual(answer.items.map((item) => [item.resource.label, item.rule, item.path]), [
    ["front", "depends_through_another_resource", ["targets", "has_binding", "targets", "has_binding"]],
    ["worker-a", "binds_directly", ["targets", "has_binding"]],
  ]);
});

test("the answer is partial when one Worker's bindings could not be read", async () => {
  const cloud = demoCloud();
  cloud.rows("workers.list", ACCOUNT_A).push({ id: "front" });
  cloud.fault = ({ operation, path }) => (operation === "workers.settings" && path["script_name"] === "front" ? fail("denied") : undefined);
  const { graph, snapshot } = await graphOf(cloud);
  const answer = workersDependingOn(graph, find(snapshot, "d1_database").ref);
  assert.equal(answer.status, "partial");
  assert.deepEqual(answer.missingEvidence.map((item) => [item.kind, item.reason, item.subject]), [["binding", "denied", find(snapshot, "worker", "front").ref]]);
});

test("which routes reach this deployment", async () => {
  const { graph, snapshot } = await graphOf();
  const active = graph.neighbours(find(snapshot, "worker").ref, "out", "serves_via")[0]!;
  const old = snapshot.nodes.find((node) => node.kind === "deployment" && node.label === "worker-a deployment" && node.ref !== active.ref)!;
  assert.deepEqual(names(routesReaching(graph, active.ref)), ["domain:app.demo.example", "route:api.demo.example/*"]);
  assert.deepEqual(names(routesReaching(graph, old.ref)), []);
  assert.throws(() => routesReaching(graph, find(snapshot, "queue", "queue-a").ref), { code: "invalid" });
});

test("a version with no share of traffic is reached by no route", async () => {
  const cloud = demoCloud();
  cloud.rows("workers.deployments", ACCOUNT_A, "worker-a")[0]!["versions"] = [{ version_id: "ver-2", percentage: 100 }, { version_id: "ver-1", percentage: 0 }];
  const { graph, snapshot } = await graphOf(cloud);
  assert.equal(routesReaching(graph, find(snapshot, "version", "v2").ref).items.length, 2);
  assert.equal(routesReaching(graph, find(snapshot, "version", "v1").ref).items.length, 0);
});

test("which queues have missing consumers", async (t) => {
  const { graph } = await graphOf();
  const answer = queuesMissingConsumers(graph);
  assert.deepEqual(answer.items.map((item) => [item.resource.label, item.rule]), [["queue-a-dlq", "dead_letter_queue_without_consumer"]]);
  assert.equal(answer.status, "complete");
  await t.test("a consumer whose Worker is gone", async () => {
    const cloud = demoCloud().list("queues.consumers", ACCOUNT_A, [{ consumer_id: "c", type: "worker", script_name: "gone" }], fakeId("q-a"));
    assert.deepEqual(queuesMissingConsumers((await graphOf(cloud)).graph).items.map((item) => item.rule).sort(), ["consumer_worker_missing", "no_consumer"]);
  });
  await t.test("consumers that could not be read are not missing", async () => {
    const cloud = demoCloud();
    cloud.fault = ({ operation }) => (operation === "queues.consumers" ? fail("timeout") : undefined);
    const partial = queuesMissingConsumers((await graphOf(cloud)).graph);
    assert.deepEqual([partial.status, partial.items], ["partial", []]);
  });
  await t.test("a pull consumer needs no Worker", async () => {
    const cloud = demoCloud().list("queues.consumers", ACCOUNT_A, [{ consumer_id: "c", type: "http_pull" }], fakeId("q-dlq"));
    assert.deepEqual(queuesMissingConsumers((await graphOf(cloud)).graph).items, []);
  });
});

test("which resources depend on this binding", async () => {
  const { graph, snapshot } = await graphOf();
  const answer = dependentsOf(graph, find(snapshot, "binding", "DB").ref);
  assert.equal(answer.items.find((item) => item.rule === "direct")?.resource.label, "worker-a");
  assert.ok(names(answer).includes("route:api.demo.example/*"));
  assert.ok(!names(answer).includes("d1_database:db-a"));
});

test("which resources a change affects, by action", async () => {
  const { graph, snapshot } = await graphOf();
  const database = find(snapshot, "d1_database").ref;
  const effects = (action: "update" | "replace" | "delete", ref = database): Map<string, string | undefined> => new Map(affectedBy(graph, { ref, action }).items.map((item) => [`${item.resource.kind}:${item.resource.label}`, item.effect]));
  assert.equal(effects("delete").get("binding:DB"), "broken");
  assert.equal(effects("replace").get("binding:DB"), "rebind");
  assert.equal(effects("update").get("binding:DB"), "review");
  assert.equal(effects("delete").get("worker:worker-a"), "review");
  const worker = effects("delete", find(snapshot, "worker").ref);
  assert.equal(worker.get("binding:DB"), "removed");
  assert.equal(worker.get("version:v2"), "removed");
  assert.equal(worker.get("route:api.demo.example/*"), "broken");
  assert.ok(!worker.has("d1_database:db-a"), "storage outlives the Worker");
  assert.equal(effects("delete", find(snapshot, "zone").ref).get("dns_record:www.demo.example"), "removed");
});

test("an observed graph has no configuration to name, and says so", async () => {
  const { graph, snapshot } = await graphOf();
  const answer = configurationsForMigration(graph, find(snapshot, "d1_database").ref);
  assert.deepEqual(answer.items, []);
  assert.equal(answer.status, "partial");
  assert.ok(answer.missingEvidence.some((item) => item.kind === "config" && item.reason === "link_missing"));
});

test("which evidence is missing", async () => {
  const cloud = demoCloud();
  cloud.fault = ({ operation }) => (operation === "kv.list" ? fail("rate_limited") : undefined);
  const { graph, snapshot } = await graphOf(cloud);
  const answer = missingEvidence(graph);
  assert.ok(answer.missingEvidence.some((item) => item.kind === "kv_namespace" && item.reason === "rate_limited"));
  const binding = find(snapshot, "binding", "CACHE").ref;
  assert.deepEqual(missingEvidence(graph, binding).missingEvidence.map((item) => item.reason), ["unknown", "unresolved_reference"]);
  assert.equal(missingEvidence(graph, find(snapshot, "queue", "queue-a").ref).status, "complete");
});

test("an unresolved binding makes every answer about its kind partial", async () => {
  const cloud = demoCloud();
  delete cloud.rows("workers.settings", ACCOUNT_A, "worker-a").find((item) => item["name"] === "QUEUE")!["queue_name"];
  const { graph, snapshot } = await graphOf(cloud);
  assert.equal(workersDependingOn(graph, find(snapshot, "queue", "queue-a").ref).status, "partial");
});

test("callers of a model or a gateway cannot be ruled out, callers of an index can", async () => {
  const { graph, snapshot } = await graphOf();
  const status = (label: string): string => workersDependingOn(graph, find(snapshot, "ai_service", label).ref).status;
  assert.deepEqual([status("@cf/demo/model"), status("gw-a"), status("index-a")], ["partial", "partial", "complete"]);
});

test("an unknown ref is refused with the same error as a foreign one", async () => {
  const { graph } = await graphOf();
  for (const ask of [workersDependingOn, dependentsOf, routesReaching, configurationsForMigration, missingEvidence]) assert.throws(() => ask(graph, `ref_${"0".repeat(40)}`), { code: "denied" });
});

test("damaged graphs are refused as a whole", async () => {
  const { snapshot } = await graphOf();
  const [node] = snapshot.nodes;
  const [edge] = snapshot.edges;
  const damage: Record<string, Partial<Snapshot>> = {
    missing_endpoint: { nodes: snapshot.nodes.filter((item) => item.ref !== edge!.to) },
    duplicate_node: { nodes: [...snapshot.nodes, node!] },
    duplicate_edge: { edges: [...snapshot.edges, edge!] },
    revision_mismatch: { nodes: snapshot.nodes.map((item) => (item === node ? { ...item, label: "changed" } : item)) },
    invalid_edge_kinds: { edges: [{ ...edge!, kind: "hosts" === edge!.kind ? "targets" : "hosts" }] },
    malformed_edge: { edges: [{ ...edge!, to: "worker-a" }] },
    malformed_node: { nodes: [{ ...node!, kind: "nonsense" as never }], edges: [] },
    unknown_cell: { cells: [] },
  };
  for (const [problem, change] of Object.entries(damage)) assert.throws(() => new ResourceGraph(sealSnapshot({ ...snapshot, ...change })), new RegExp(problem, "u"));
});
