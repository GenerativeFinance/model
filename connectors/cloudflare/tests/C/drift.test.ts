/** Work package 4: snapshots, partial scans and drift. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { compareSnapshots, freshness } from "../../inventory/drift.ts";
import { OPERATIONS } from "../../inventory/operations.ts";
import type { ProviderFailureCode } from "../../inventory/ports.ts";
import type { Snapshot } from "../../inventory/snapshot.ts";
import { ACCOUNT_A, allowAll, demoCloud, denyWhen, EPOCH, fail, fakeId, find, fixedClock, fullApprovals, ok, scan, scopeA, ZONE_A } from "./cloud.ts";

const scope = scopeA({ approvals: fullApprovals });
const labels = (items: readonly { kind: string; label: string }[]): string[] => items.map((item) => `${item.kind}:${item.label}`);
let base: Snapshot;
test.before(async () => { base = (await scan({ scope })).snapshot; });

test("two scans of an unchanged estate show no drift", async () => {
  const { snapshot } = await scan({ scope, clock: fixedClock(EPOCH + 5000) });
  const drift = compareSnapshots(base, snapshot);
  assert.deepEqual([drift.added, drift.changed, drift.removed, drift.unknown, drift.edges, drift.unverified], [[], [], [], [], [], []]);
  assert.equal(drift.unchanged, base.nodes.length);
  assert.ok(drift.conclusive);
  assert.notEqual(drift.base, drift.next);
  assert.equal(base.contentDigest, snapshot.contentDigest);
});

test("added, changed and removed records are told apart, with their relationships", async () => {
  const cloud = demoCloud()
    .list("r2.list", ACCOUNT_A, [])
    .list("d1.list", ACCOUNT_A, [{ uuid: "d1-a", name: "db-a", version: "beta", num_tables: 9, jurisdiction: "eu" }, { uuid: "d1-b", name: "db-b" }]);
  const { snapshot } = await scan({ scope, cloud });
  const drift = compareSnapshots(base, snapshot);
  assert.deepEqual(labels(drift.added), ["d1_database:db-b"]);
  // The table count also moved. It is a measurement, so it is not drift.
  assert.deepEqual(drift.changed.map((item) => [item.label, item.fields]), [["db-a", [{ field: "engine_version", before: "production", after: "beta" }]]]);
  assert.deepEqual(drift.removed.map((item) => [item.label, item.basis]), [["bucket-a", "complete_scan"]]);
  const bucket = find(base, "r2_bucket").ref;
  assert.deepEqual(drift.edges.filter((edge) => edge.to === bucket).map((edge) => `${edge.kind}:${edge.change}`).sort(), ["owns:removed", "targets:removed"]);
});

test("children of a removed parent are removed with it, and only then", async () => {
  const { snapshot } = await scan({ scope, cloud: demoCloud().list("workers.list", ACCOUNT_A, []) });
  const drift = compareSnapshots(base, snapshot);
  assert.equal(drift.removed.find((item) => item.kind === "worker")?.basis, "complete_scan");
  assert.equal(drift.removed.find((item) => item.kind === "version")?.basis, "parent_removed");

  const cloud = demoCloud();
  cloud.fault = ({ operation }) => (operation === "workers.list" ? fail("unavailable") : undefined);
  const failed = compareSnapshots(base, (await scan({ scope, cloud })).snapshot);
  assert.deepEqual(failed.removed, []);
  assert.equal(failed.unknown.find((item) => item.kind === "version")?.reason, "not_scanned");
});

test("no failure of any operation, in any form, marks anything as deleted or changed", async () => {
  const codes: ProviderFailureCode[] = ["denied", "unavailable", "unsupported", "not_entitled", "not_found", "rate_limited", "timeout", "internal"];
  const used = new Set((await (async () => { const cloud = demoCloud(); await scan({ scope, cloud }); return cloud; })()).calls.map((call) => call.operation));
  let cases = 0;
  for (const operation of used) {
    const faults = [...codes.map((code) => () => fail(code)), () => "throw" as const, () => ok("<html>"), () => ok([{ unexpected: true }])];
    for (const [index, fault] of faults.entries()) {
      const cloud = demoCloud();
      cloud.fault = (request) => (request.operation === operation ? fault() : undefined);
      const drift = compareSnapshots(base, (await scan({ scope, cloud })).snapshot);
      const where = `${operation} fault ${index}`;
      assert.deepEqual(labels(drift.removed), [], where);
      assert.deepEqual(drift.edges.filter((edge) => edge.change === "removed" || edge.change === "changed"), [], where);
      assert.deepEqual(drift.changed, [], where);
      cases += 1;
    }
  }
  assert.ok(cases > 300);
});

test("a policy that closes one read hides nothing as a deletion", async () => {
  for (const operation of Object.keys(OPERATIONS)) {
    const { snapshot } = await scan({ scope, policy: denyWhen((request) => request.operation === operation) });
    const drift = compareSnapshots(base, snapshot);
    assert.deepEqual([labels(drift.removed), drift.changed], [[], []], operation);
  }
});

test("a scan cut off by a page limit reports the rest as unknown", async () => {
  const many = Array.from({ length: 30 }, (_, index) => ({ uuid: `db-${index}`, name: `db-${index}` }));
  const cloud = demoCloud().list("d1.list", ACCOUNT_A, many);
  cloud.pageSize = 10;
  const { snapshot: full } = await scan({ scope, cloud });
  const { snapshot: cut } = await scan({ scope, cloud, limits: { maxPages: 2 } });
  const drift = compareSnapshots(full, cut);
  assert.deepEqual(drift.removed, []);
  assert.equal(drift.unknown.filter((item) => item.kind === "d1_database" && item.reason === "scan_incomplete").length, 10);
  assert.ok(!drift.conclusive);
});

test("a narrower scope is a scope change, not a deletion", async () => {
  const [account] = scope.accounts;
  const { snapshot: narrowed } = await scan({ scope: { ...scope, accounts: [{ ...account!, allow: { d1_database: [] } }] } });
  assert.equal(compareSnapshots(base, narrowed).unknown.find((item) => item.kind === "d1_database")?.reason, "scope_changed");
  const { snapshot: noZone } = await scan({ scope: { ...scope, accounts: [{ ...account!, zones: [] }] } });
  const drift = compareSnapshots(base, noZone);
  assert.ok(drift.unknown.some((item) => item.kind === "dns_record" && item.reason === "scope_changed"));
  assert.ok(!drift.removed.some((item) => ["zone", "dns_record", "route"].includes(item.kind)));
});

test("withdrawing an approval is not a schema change", async () => {
  const { snapshot } = await scan({ scope: scopeA({ approvals: { ...fullApprovals, d1Schema: [] } }) });
  const drift = compareSnapshots(base, snapshot);
  assert.ok(!drift.changed.some((item) => item.kind === "d1_database"));
  assert.ok(drift.unverified.some((item) => item.kind === "d1_database" && item.fields.includes("schema_digest")));
});

test("a moved binding shows as one edge removed and one added", async () => {
  const change = (cloud: ReturnType<typeof demoCloud>, database: string): typeof cloud => {
    cloud.list("d1.list", ACCOUNT_A, [{ uuid: "d1-a", name: "db-a" }, { uuid: "d1-b", name: "db-b" }]);
    cloud.rows("workers.settings", ACCOUNT_A, "worker-a").find((item) => item["name"] === "DB")!["database_id"] = database;
    return cloud;
  };
  const before = (await scan({ scope, cloud: change(demoCloud(), "d1-a") })).snapshot;
  const after = (await scan({ scope, cloud: change(demoCloud(), "d1-b") })).snapshot;
  const drift = compareSnapshots(before, after);
  assert.deepEqual(drift.edges.map((edge) => [edge.kind, edge.change]).sort(), [["targets", "added"], ["targets", "removed"]]);
});

test("snapshots of different projects, planes or integrations are not compared", async () => {
  const other = (await scan({ scope: { ...scope, project: "other-demo" } })).snapshot;
  assert.throws(() => compareSnapshots(base, other), { code: "conflict" });
  assert.throws(() => compareSnapshots(base, { ...base, plane: "intended" }), { code: "conflict" });
  assert.throws(() => compareSnapshots(base, { ...base, integration: "live" }), { code: "conflict" });
});

test("freshness is per reading, and a reading from the future is stale", async () => {
  const clock = fixedClock();
  const cloud = demoCloud();
  cloud.fault = () => void (clock.at += 1000);
  const { snapshot } = await scan({ scope, cloud, clock, policy: allowAll });
  const ages = freshness(snapshot, clock.at, 20_000);
  assert.ok(ages.some((item) => item.stale) && ages.some((item) => !item.stale));
  assert.ok(freshness(snapshot, EPOCH - 1, 20_000).every((item) => item.stale));
});

test("every record names its source", () => {
  for (const { provenance } of [...base.nodes, ...base.edges]) {
    assert.ok(provenance.source === "derived" || (provenance.source === "provider" && Object.hasOwn(OPERATIONS, provenance.operation)));
    assert.equal(provenance.observedAt, "2026-01-01T00:00:00.000Z");
  }
});

test("a zone read that fails leaves its records unknown", async () => {
  const cloud = demoCloud().item("zones.get", ZONE_A, undefined);
  const drift = compareSnapshots(base, (await scan({ scope, cloud })).snapshot);
  assert.deepEqual(drift.removed, []);
  assert.ok(drift.unknown.some((item) => item.kind === "zone"));
  assert.ok(fakeId("q-a").length === 32);
});

test("a routine gap in a side read does not hide a real change", async () => {
  const cloud = demoCloud();
  const base = (await scan({ cloud })).snapshot;
  cloud.list("r2.list", ACCOUNT_A, [{ name: "bucket-a", location: "WEUR", storage_class: "InfrequentAccess", jurisdiction: "default" }]);
  delete cloud.rows("d1.list", ACCOUNT_A)[0]!["jurisdiction"];
  const drift = compareSnapshots(base, (await scan({ cloud })).snapshot);
  assert.ok(base.gaps.some((gap) => gap.code === "approval_required" && gap.kind === "d1_database"));
  assert.deepEqual(drift.changed.map((item) => [item.label, item.fields.map((field) => field.field)]), [["db-a", ["jurisdiction"]], ["bucket-a", ["storage_class"]]]);
  assert.deepEqual(drift.unverified, []);
});
