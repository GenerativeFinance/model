import assert from "node:assert/strict";
import { test } from "node:test";
import {
  absence, compareManifests, compareRevisions, DeploymentEvidence, InventoryCoverage, inventoryPart, readable, REGISTRY_DIGEST, serves, servingDigest,
  SourceRevision, stateOf, versionRefOf,
} from "../../index.ts";
import type { ToolManifest } from "../../index.ts";
import manifest from "../../contracts/v1/generated/manifest.json" with { type: "json" };
import { ACCOUNT_ID, FIXED_TIME } from "../../testing.ts";

const seen = { observed_at: "2026-01-01T00:00:00Z", integration: "mock" as const, registry: REGISTRY_DIGEST };
const revision = (over: object = {}) => SourceRevision.parse({
  contract: "gefi.cloudflare.source-revision.v1", ...seen, ref: "ref-a", kind: "worker", operation: "workers.settings.get", basis: "content", digest: "1".repeat(64), ...over,
});

test("two revisions are compared only when they were read the same way", () => {
  assert.equal(compareRevisions(revision(), revision()), "same");
  assert.equal(compareRevisions(revision(), revision({ digest: "2".repeat(64) })), "changed");
  const unlike = [
    { ref: "ref-b" }, { basis: "etag" }, { operation: "workers.scripts.list" }, { integration: "live" }, { registry: "3".repeat(64) },
    { basis: "none", digest: null }, { observed_at: "2025-12-31T00:00:00Z" },
  ];
  for (const over of unlike) assert.equal(compareRevisions(revision(), revision(over)), "unknown", JSON.stringify(over));
  assert.throws(() => revision({ digest: null }));
  assert.throws(() => revision({ basis: "none" }));
  assert.throws(() => revision({ ref: ACCOUNT_ID }), "a provider identifier is not a handle");
});

test("absence is proven only by a complete list without a blind spot", () => {
  const whole = { complete: true, gaps: [], nextCursor: null };
  const inventory = InventoryCoverage.parse({
    contract: "gefi.cloudflare.inventory-coverage.v1", ...seen, account_ref: "acct-a",
    parts: [
      inventoryPart("worker", null, 3, [whole]), inventoryPart("queue", null, 100, [{ complete: false, gaps: [], nextCursor: "abc" }]),
      inventoryPart("d1_database", null, 0, "denied"), inventoryPart("r2_bucket", null, 2, [whole]), inventoryPart("worker_route", "zone-a", 0, [whole]),
      inventoryPart("kv_namespace", null, 0, null),
    ],
  });
  assert.equal(absence(inventory, "worker"), "proven");
  assert.equal(absence(inventory, "worker_route", "zone-a"), "proven");
  for (const kind of ["queue", "d1_database", "kv_namespace", "pages_project"] as const) assert.equal(absence(inventory, kind), "unknown", kind);
  assert.equal(absence(inventory, "worker_route", "zone-b"), "unknown", "another zone was not listed");
  const buckets = inventory.parts.find((part) => part.kind === "r2_bucket")!;
  assert.equal(absence(inventory, "r2_bucket"), buckets.blind_spot === null ? "proven" : "unknown");
  assert.notEqual(buckets.blind_spot, null, "a list of buckets shows one jurisdiction only");
  assert.deepEqual(inventory.parts[1]!.gaps, ["pages_left"]);
  assert.throws(() => inventoryPart("worker_route", null, 0, [whole]), TypeError);
  const [first] = inventory.parts;
  for (const parts of [[first, first], [{ ...first, state: "partial" }], [{ ...first, gaps: ["denied"] }], [{ ...first, state: "failed", gaps: ["list_failed"], seen: 3 }]]) {
    assert.equal(InventoryCoverage.safeParse({ ...inventory, parts }).success, false, JSON.stringify(parts));
  }
});

test("a gap on an early page is not forgotten", () => {
  const page = (over: object) => ({ complete: false, gaps: [] as string[], nextCursor: null as string | null, ...over });
  const state = (pages: Parameters<typeof inventoryPart>[3]) => { const part = inventoryPart("worker", null, 5, pages); return [part.state, part.gaps]; };
  assert.deepEqual(state([page({ gaps: ["source_changed"], nextCursor: "abc" }), page({ complete: true })]), ["partial", ["source_changed"]]);
  assert.deepEqual(state([page({ nextCursor: "abc" }), page({ complete: true })]), ["complete", []]);
  assert.deepEqual(state([page({})]), ["partial", ["coverage_incomplete"]]);
  assert.throws(() => state([]), TypeError);
  assert.throws(() => state([page({}), page({ complete: true })]), TypeError);
});

test("deployment evidence matches a plan's state, keeps its origin and never qualifies", () => {
  const worker = { accountId: ACCOUNT_ID, nativeId: "worker-a" };
  const [one, two] = ["v1", "v2"].map((id) => versionRefOf(worker, id));
  const evidence = (shares: readonly (readonly [string, string])[], over: object = {}) => {
    const serving = shares.map(([version, percent]) => ({ version, percent }));
    return { contract: "gefi.cloudflare.deployment-evidence.v1", ...seen, ref: "ref-a", serving, state_digest: stateOf("ref-a", serving), audit_id: "audit-1", qualifies: false, ...over };
  };
  const good = DeploymentEvidence.parse(evidence([[one!, "90"], [two!, "10.0"]]));
  const planned = { ref: "ref-a", stateDigest: servingDigest("ref-a", [{ version: two!, percent: 10 }, { version: one!, percent: 90 }]) };
  const now = Date.parse(FIXED_TIME);
  assert.deepEqual(serves(good, planned, now, 60_000), { state: "serving", integration: "mock" });
  assert.equal(serves(good, { ...planned, stateDigest: "0".repeat(64) }, now, 60_000).state, "different");
  assert.equal(serves(good, planned, now + 60_001, 60_000).state, "unknown", "too old");
  assert.equal(serves(good, planned, now - 1, 60_000).state, "unknown", "from the future");
  assert.equal(serves(good, { ...planned, ref: "ref-b" }, now, 60_000).state, "unknown");
  const fraction = DeploymentEvidence.parse(evidence([[one!, "99.5"], [two!, "0.5"]]));
  assert.equal(fraction.state_digest, null);
  assert.equal(serves(fraction, planned, now, 60_000).state, "different");
  const bad: Readonly<Record<string, object>> = {
    "99 percent": evidence([[one!, "99"]]), "one version twice": evidence([[one!, "50"], [one!, "50"]]), "more than 100": evidence([[one!, "100.1"]]), qualified: evidence([[one!, "100"]], { qualifies: true }),
    "another state": evidence([[one!, "100"]], { state_digest: "0".repeat(64) }), "a provider identifier": evidence([["00000000-0000-4000-8000-0000000000d1", "100"]]), nothing: evidence([]),
  };
  for (const [name, each] of Object.entries(bad)) assert.equal(DeploymentEvidence.safeParse(each).success, false, name);
});

test("a stored document is read, newer, or not known", () => {
  assert.equal(readable(manifest), "read");
  assert.equal(readable({ contract: "gefi.cloudflare.plan.v1" }), "read");
  assert.equal(readable({ contract: "gefi.cloudflare.plan.v2" }), "read");
  assert.equal(readable({ contract: "gefi.cloudflare.plan.v3" }), "newer");
  for (const each of [null, "x", {}, { contract: 1 }, { contract: "gefi.cloudflare.constructor.v1" }, { contract: "gefi.cloudflare.plan.v0" }, { contract: "gefi.cloudflare.plan.v1 " }]) {
    assert.equal(readable(each), "unknown", JSON.stringify(each));
  }
});

test("two versions of the tools are compared, and what may break a caller is marked", () => {
  const before = manifest as ToolManifest;
  assert.deepEqual(compareManifests(before, structuredClone(before)), []);
  const [first, second, ...rest] = before.tools;
  assert.deepEqual(compareManifests(before, { ...before, tools: [{ ...first!, paged: !first!.paged }, second!, ...rest] }),
    [{ tool: first!.name, change: "paged", breaks: true }]);
  const after = {
    ...before, registry: "0".repeat(64),
    tools: [{ ...first!, inputDigest: "0".repeat(64), privileges: [...first!.privileges, "X"] }, ...rest, { ...second!, name: "cf_new" }],
  };
  assert.deepEqual(compareManifests(before, after), [
    { tool: null, change: "registry", breaks: false }, { tool: first!.name, change: "input", breaks: true }, { tool: first!.name, change: "privileges", breaks: true },
    { tool: second!.name, change: "removed", breaks: true }, { tool: "cf_new", change: "added", breaks: false },
  ]);
});
