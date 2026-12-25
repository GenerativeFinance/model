/**
 * Reads the product repository at the pinned commit. Set GEFI_REPO to a clone. Without one the test is skipped, which means
 * `not_run`, not passed. Reads git blobs only: nothing in that repository is executed or changed.
 */
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { test } from "node:test";
import { ResourceGraph } from "../../../inventory/graph.ts";
import { configurationsForMigration, queuesMissingConsumers, workersDependingOn } from "../../../inventory/impact.ts";
import type { RuleId } from "../../../inventory/intent/reconcile.ts";
import { drawing, find } from "../cloud.ts";
import { gefiIntent, PRODUCT_COMMIT, repositoryAt } from "./profile.ts";

const root = process.env["GEFI_REPO"] ?? "";

test("the product repository reconciles at its pinned commit", { skip: root === "" || !existsSync(root) ? "not_run: GEFI_REPO names no clone" : false }, () => {
  const files = repositoryAt(root);
  const { snapshot, findings } = gefiIntent(files, "2026-01-01T00:00:00Z");
  assert.deepEqual([snapshot.plane, snapshot.integration], ["intended", "repository"]);
  // Eight service bindings name a Worker and, separately, an environment. Which Worker is meant stays open.
  assert.deepEqual(snapshot.gaps.map((gap) => gap.code), Array.from({ length: 8 }, () => "ambiguous_name"));
  assert.ok(snapshot.nodes.every((node) => node.provenance.commit === PRODUCT_COMMIT && !["deployment", "version", "build"].includes(node.kind)));
  assert.equal(gefiIntent(files, "2026-01-01T00:00:00Z").snapshot.digest, snapshot.digest);

  const edges = drawing(snapshot);
  for (const expected of [
    "domain:gefi.io -hosts-> pages_project:gefi", "route:api.gefi.io/* -routes_to-> worker:gefi-api-prod", "binding:REGIONAL_EU -targets-> worker:gefi-api-eu",
    "queue_consumer:gefi-intel-indexer consumes gefi-intel-ingest -consumes-> queue:gefi-intel-ingest",
  ]) assert.ok(edges.includes(expected), expected);

  const count = (rule: RuleId): number => findings.filter((item) => item.rule === rule).length;
  assert.deepEqual(
    (["service_environment_mismatch", "shared_placeholder", "environment_name_conflict", "legacy_configuration", "duplicate_name", "binding_never_declared", "no_deployment_path", "not_provisioned", "residency_not_enforced"] as const).map((rule) => [rule, count(rule)]),
    [["service_environment_mismatch", 8], ["shared_placeholder", 4], ["environment_name_conflict", 1], ["legacy_configuration", 1], ["duplicate_name", 1], ["binding_never_declared", 2], ["no_deployment_path", 4], ["not_provisioned", 3], ["residency_not_enforced", 1]],
  );
  for (const { evidence } of findings) for (const { path, line } of evidence) assert.ok((files.read(path) ?? "").split("\n").length >= line, `${path}:${line}`);

  const graph = new ResourceGraph(snapshot);
  const database = find(snapshot, "d1_database", "gefi-api-prod").ref;
  assert.deepEqual(workersDependingOn(graph, database).items.map((item) => item.resource.label), ["gefi-api-prod"]);
  assert.ok(configurationsForMigration(graph, database).items.length >= 2);
  assert.ok(!queuesMissingConsumers(graph).items.some((item) => item.resource.label === "gefi-intel-ingest"));
});
