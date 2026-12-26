/** Relations of specialist profiles. Profiles in the first tests are synthetic. integration: mock */
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { test } from "node:test";
import { mapSpecialists, readiness, restingOn, type SpecialistMap, type SpecialistProfile, type VersionRecord } from "../../inventory/specialists.ts";
import { COMMIT } from "./cloud.ts";
import { BUCKET, dataset, register, right, specialist } from "./gefi/admission.ts";
import { ESTATE_COMMIT } from "./gefi/estate.ts";
import { repositoryAt } from "./gefi/profile.ts";
import { gefiProfiles } from "./gefi/specialists.ts";

const [A, B] = ["a".repeat(64), "b".repeat(64)];
const source = { path: "synthetic.json", pointer: "/0", digest: A };
const version = (id: string, extra: Partial<VersionRecord> = {}): VersionRecord => ({ id, source, expectedDigest: A, engine: { id: "engine.run", path: "engine.py", digest: B, expectedDigest: B }, datasets: ["synthetic-prices"], ...extra });
const profile = (id: string, extra: Partial<SpecialistProfile> = {}): SpecialistProfile => ({
  id, standing: "original", parent: null, domain: "synthetic", versions: [version(`${id}-1`)], evidence: [{ id: `${id}-protocol`, digest: A, outcome: "passed", admitted: true }], evaluation: "passed", owner: "team-a", withdrawnAt: null, source, ...extra,
});
function prepared() {
  const log = register();
  log.add(dataset("prices"));
  for (const kind of ["storage", "index", "rag"] as const) log.decide(right("prices", kind));
  log.approve(specialist("prices", "spec-a", ["retrieval"]));
  return log;
}
const map = (...profiles: SpecialistProfile[]): SpecialistMap => mapSpecialists(COMMIT, profiles, { register: prepared(), project: "demo-gefi" });
const ask = { use: "retrieval", project: "demo-gefi", jurisdiction: "eu" } as const;
const blockers = (item: SpecialistMap, id = "spec-a", log = prepared()): readonly string[] => readiness(item, log, id, item.profiles.find((entry) => entry.id === id)?.versions[0]?.id ?? "none", ask).blockers;

test("a complete chain runs from the profile to the bucket, and ends in a review", () => {
  const complete = map(profile("spec-a"));
  assert.ok(complete.relations.every((item) => item.state === "recorded"));
  assert.deepEqual(complete.relations.map((item) => item.kind), ["has_version", "calculated_by", "needs_dataset", "stored_in", "supported_by", "evaluated_as", "owned_by"]);
  for (const [type, id] of [["resource", BUCKET], ["dataset", "synthetic-prices"], ["engine", "engine.run"], ["version", "spec-a-1"]] as const) assert.deepEqual(restingOn(complete, type, id), ["spec-a"], id);
  assert.deepEqual(readiness(complete, prepared(), "spec-a", "spec-a-1", ask).outcome, "needs_review");
});

test("each gap in the records blocks", () => {
  const cases: readonly [string, Partial<SpecialistProfile>, string[]][] = [
    ["no owner", { owner: null }, ["owner_not_assigned"]],
    ["no evidence", { evidence: [], evaluation: "none" }, ["evaluation_none", "no_admitted_evidence"]],
    ["a study passed but is not admitted", { evidence: [{ id: "s", digest: A, outcome: "passed", admitted: false }] }, ["no_admitted_evidence"]],
    ["failed", { evidence: [{ id: "s", digest: A, outcome: "failed", admitted: true }], evaluation: "failed" }, ["admitted_evidence_failed", "evaluation_failed", "no_admitted_evidence"]],
    ["one of two protocols failed", { evidence: [{ id: "p", digest: A, outcome: "passed", admitted: true }, { id: "q", digest: A, outcome: "failed", admitted: true }] }, ["admitted_evidence_failed"]],
    ["empty data list", { versions: [version("v", { datasets: [] })] }, ["data_need_not_recorded"]],
    ["nothing pinned", { versions: [version("v", { expectedDigest: null, engine: { id: "e", path: "e.py", digest: A, expectedDigest: null } })] }, ["declaration_digest_not_pinned", "engine_digest_not_pinned"]],
    ["withdrawn", { withdrawnAt: "2026-01-01T00:00:00Z" }, ["withdrawn"]],
    ["data need unknown", { versions: [version("v", { datasets: null })] }, ["data_need_not_recorded"]],
    ["data need unnamed", { versions: [version("v", { datasets: null, unnamedData: "snapshot" })] }, ["dataset_not_named"]],
    ["engine changed", { versions: [version("v", { engine: { id: "e", path: "e.py", digest: A, expectedDigest: B } })] }, ["engine_digest_differs"]],
    ["engine gone", { versions: [version("v", { engine: { id: "e", path: "e.py", digest: null, expectedDigest: B } })] }, ["engine_file_missing"]],
    ["declaration changed", { versions: [version("v", { expectedDigest: B })] }, ["declaration_digest_differs"]],
    ["dataset without a record", { versions: [version("v", { datasets: ["synthetic-none"] })] }, ["dataset_refused"]],
    ["two versions of one name", { versions: [version("v"), version("v")] }, ["duplicate_version"]],
  ];
  for (const [name, change, expected] of cases) assert.deepEqual(blockers(map(profile("spec-a", change))), expected, name);
  assert.deepEqual(blockers(map(profile("spec-a", { versions: [version("v", { datasets: "none" })] }))), []);
  assert.deepEqual(blockers(map(profile("spec-a")), "spec-b"), ["not_recorded"]);
});

test("a revoked dataset blocks every profile that needs it", () => {
  const log = prepared();
  log.revoke({ datasetId: "synthetic-prices" });
  assert.deepEqual(blockers(map(profile("spec-a")), "spec-a", log), ["dataset_refused"]);
});

test("an extension never becomes a definition, and broken parents are reported", () => {
  const extension = (id: string, parent: string | null) => profile(id, { standing: "extension", parent });
  const found = map(profile("spec-a"), extension("ext-ok", "spec-a"), extension("ext-lost", "spec-z"), extension("ext-none", null), extension("loop-1", "loop-2"), extension("loop-2", "loop-1"), profile("odd", { parent: "spec-a" }));
  assert.deepEqual(found.problems, [{ profile: "ext-lost", problem: "parent_unknown" }, { profile: "ext-none", problem: "parent_missing" }, { profile: "loop-1", problem: "parent_cycle" }, { profile: "loop-2", problem: "parent_cycle" }, { profile: "odd", problem: "parent_not_original" }]);
  assert.ok(blockers(found, "ext-ok").includes("not_an_accepted_definition"));
  assert.deepEqual(map(profile("spec-a"), profile("spec-a")).problems.map((item) => item.problem).sort(), ["duplicate_id", "duplicate_version", "duplicate_version"]);
  assert.equal(map(profile("spec-a"), profile("spec-b")).digest, map(profile("spec-b"), profile("spec-a")).digest, "the order of the input does not matter");
});

const root = process.env["GEFI_REPO"] ?? "";
test("GeFi's records give 92 profiles and no invented link", { skip: root === "" || !existsSync(root) ? "not_run: GEFI_REPO names no clone" : false }, () => {
  const files = repositoryAt(root, ESTATE_COMMIT);
  const result = mapSpecialists(ESTATE_COMMIT, gefiProfiles(files));
  const count = (kind: string, state: string, reason: string | null = null): number => result.relations.filter((item) => item.kind === kind && item.state === state && item.reason === reason).length;
  assert.equal(result.profiles.length, 92);
  assert.deepEqual([count("has_version", "recorded"), count("has_version", "missing", "no_declared_version")], [120, 21]);
  assert.deepEqual([count("calculated_by", "recorded"), count("calculated_by", "recorded", "engine_digest_not_pinned")], [114, 6]);
  assert.deepEqual([count("needs_dataset", "missing", "data_need_not_recorded"), count("needs_dataset", "missing", "dataset_not_named"), count("needs_dataset", "recorded")], [106, 1, 0]);
  assert.deepEqual([count("supported_by", "recorded"), count("supported_by", "missing", "no_admitted_evidence"), count("owned_by", "missing", "owner_not_assigned")], [46, 46, 92]);
  assert.deepEqual(result.problems, [{ profile: "model-working-capital-forecaster", problem: "duplicate_version" }]);
  assert.ok(!result.relations.some((item) => item.state === "conflicting" || item.kind === "stored_in"));
  // Every id is one that the owner wrote.
  const catalogue = files.read("platform/packages/schemas/src/domain/catalogue.v1.json")!;
  assert.ok(result.profiles.every((item) => catalogue.includes(`"${item.id}"`)));
  const log = register();
  assert.ok(result.profiles.every((item) => item.versions.every((entry) => readiness(result, log, item.id, entry.id, ask).outcome === "blocked")), "without an owner no profile is ready");
});
