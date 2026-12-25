/** Connector metadata may add a refusal and never a permission. Every record is synthetic. integration: mock */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { History, MemoryStore } from "../../inventory/history.ts";
import { RIGHTS, RIGHTS_FOR, storageFrom, type Judgement, type ProvenanceRegister, type Right, type RightsRecord, type StorageFact, type Use, type UseRequest } from "../../inventory/provenance.ts";
import { demoCloud, EPOCH, find, fixedClock, scan, scopeA, seeded } from "./cloud.ts";
import { crosswalk, type Crosswalk } from "./gefi/crosswalk.ts";
import { BUCKET, dataset, NOW, PRESENT, register, right, rightsDecision, sourceRevision, specialist, YEAR } from "./gefi/admission.ts";

const ask = (extra: Partial<UseRequest> = {}): UseRequest => ({ datasetId: "synthetic-prices", use: "retrieval", project: "demo-gefi", specialist: "spec-a", jurisdiction: "eu", ...extra });
const codes = (answer: Judgement): string[] => answer.refusals.map((item) => (item.right === null ? item.code : `${item.code}:${item.right}`)).sort();
/** A dataset that lacks nothing for retrieval by one specialist. */
function prepared(storage?: () => StorageFact): ProvenanceRegister {
  const log = register(storage);
  log.add(dataset("prices"));
  for (const kind of ["storage", "index", "rag"] as const) log.decide(right("prices", kind));
  log.approve(specialist("prices", "spec-a", ["retrieval"]));
  return log;
}

test("a bucket that can be read authorizes nothing", () => {
  const log = register();
  log.add(dataset("prices"));
  for (const use of Object.keys(RIGHTS_FOR) as Use[]) {
    const answer = log.judge(ask({ use }));
    assert.equal(answer.outcome, "refused");
    assert.deepEqual(codes(answer), [...RIGHTS_FOR[use].map((kind) => `right_absent:${kind}`), "specialist_not_approved"].sort());
  }
});

test("a complete record ends in a question to the admission system, not in a permission", () => {
  const answer = prepared().judge(ask());
  assert.deepEqual([answer.outcome, answer.refusals, answer.validUntil], ["needs_admission", [], YEAR]);
  assert.deepEqual(codes(prepared().judge(ask({ use: "training" }))), ["right_absent:training", "specialist_not_approved"], "retrieval does not cover training");
  assert.deepEqual(codes(prepared().judge(ask({ use: "export", specialist: null }))), ["right_absent:redistribution"]);
  assert.deepEqual(codes(prepared().judge(ask({ specialist: "spec-b" }))), ["specialist_not_approved"]);
});

test("each missing, unknown or expired fact refuses", () => {
  const cases: readonly [string, (log: ProvenanceRegister) => void, Partial<UseRequest>, string[]][] = [
    ["denied later", (log) => log.decide(right("prices", "rag", { decision: "denied", decidedAt: "2026-02-01T00:00:00Z" })), {}, ["right_denied:rag"]],
    ["unknown", (log) => log.decide(right("prices", "rag", { decision: "unknown", decidedAt: "2026-02-01T00:00:00Z" })), {}, ["right_unknown:rag"]],
    ["expired right", (log) => log.decide(right("prices", "index", { decidedAt: "2026-02-01T00:00:00Z", expiresAt: NOW })), {}, ["right_expired:index"]],
    ["approval withdrawn", (log) => log.approve(specialist("prices", "spec-a", ["retrieval"], { decision: "withdrawn" })), {}, ["specialist_not_approved"]],
    ["approval expired", (log) => log.approve(specialist("prices", "spec-a", ["retrieval"], { decidedAt: "2026-02-01T00:00:00Z", expiresAt: NOW })), {}, ["specialist_not_approved"]],
    ["revoked revision", (log) => log.revoke({ datasetId: "synthetic-prices", revision: "r1" }), {}, ["revoked"]],
    ["revoked dataset", (log) => log.revoke({ datasetId: "synthetic-prices" }), {}, ["revoked"]],
    ["elsewhere", () => {}, { jurisdiction: "us" }, ["jurisdiction_not_covered"]],
    ["place not stated", () => {}, { jurisdiction: null }, ["jurisdiction_unknown"]],
    ["other revision", () => {}, { revision: "r0" }, ["revision_differs"]],
  ];
  for (const [name, change, extra, expected] of cases) {
    const log = prepared();
    change(log);
    assert.deepEqual(codes(log.judge(ask(extra))), expected, name);
  }
  const blank = register(() => ({ status: "unknown", jurisdiction: null }));
  blank.add(dataset("prices", { contentDigest: null, vintage: null, jurisdictions: null, retainUntil: null }));
  assert.deepEqual(codes(blank.judge(ask({ use: "storage", specialist: null }))), ["digest_missing", "jurisdiction_unknown", "retention_unknown", "right_absent:storage", "storage_unverified", "vintage_unknown"]);
  const old = register();
  old.add(dataset("prices", { retainUntil: "2026-05-01T00:00:00Z", storedIn: [] }));
  old.decide(right("prices", "storage"));
  assert.deepEqual(codes(old.judge(ask({ use: "storage", specialist: null }))), ["retention_ended", "storage_unknown"]);
});

test("an old grant cannot undo a refusal, and a tie goes to the refusal", () => {
  const log = prepared();
  assert.ok(log.decide(right("prices", "rag", { decision: "denied" })), "same second");
  assert.ok(!log.decide(right("prices", "rag")), "the grant sent again");
  assert.deepEqual(codes(log.judge(ask())), ["right_denied:rag"]);
  log.revoke({ datasetId: "synthetic-prices" });
  log.decide(right("prices", "rag", { decidedAt: "2026-05-01T00:00:00Z" }));
  assert.deepEqual(codes(log.judge(ask())), ["revoked"], "a later grant does not undo a revocation");
});

test("a new revision starts without rights", () => {
  const log = prepared();
  log.add(dataset("prices", { revision: "r2", retrievedAt: "2026-03-01T00:00:00Z", recordedAt: "2026-03-01T00:00:00Z", contentDigest: "a".repeat(64) }));
  const answer = log.judge(ask());
  assert.equal(answer.revision?.revision, "r2");
  assert.deepEqual(codes(answer), ["right_absent:index", "right_absent:rag", "right_absent:storage", "specialist_not_approved"]);
});

test("a cutoff selects what was published and retrieved by then", () => {
  const log = register();
  log.add(dataset("prices"));
  // Published in February and fetched in April. In March nobody here had it.
  log.add(dataset("prices", { revision: "r2", vintage: "2026-02-01T00:00:00Z", retrievedAt: "2026-04-01T00:00:00Z", recordedAt: "2026-04-01T00:00:00Z" }));
  const at = (cutoff: string): string | undefined => log.judge(ask({ cutoff })).revision?.revision;
  assert.deepEqual(["2026-01-01T12:00:00Z", "2026-01-02T00:00:00Z", "2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z"].map(at), [undefined, "r1", "r1", "r2"]);
  assert.deepEqual(codes(log.judge(ask({ cutoff: "2025-12-31T00:00:00Z" }))), ["no_revision_by_cutoff"]);
  const undated = register();
  undated.add(dataset("prices", { vintage: null }));
  assert.equal(undated.revisionAt("synthetic-prices", NOW, null), null, "an unknown publication time is never inside a cutoff");
});

/** `report` was made from `prices` and from `secret`, which another project owns. */
function derived(): ProvenanceRegister {
  const log = prepared();
  log.add(dataset("secret", { projects: ["demo-other"] }));
  log.add(dataset("report", { retrievedAt: "2026-02-01T00:00:00Z", recordedAt: "2026-02-01T00:00:00Z", transformations: [{ id: "join", version: "1", codeDigest: "b".repeat(64), inputs: [{ datasetId: "synthetic-prices", revision: "r1" }, { datasetId: "synthetic-secret", revision: "r1" }] }] }));
  for (const name of ["report", "secret"]) for (const kind of ["storage", "index", "rag"] as const) log.decide(right(name, kind));
  for (const name of ["report", "secret"]) log.approve(specialist(name, "spec-a", ["retrieval"]));
  return log;
}

test("a revision outside the boundary cannot be found by trying cutoffs", () => {
  const log = prepared();
  log.add(dataset("prices", { revision: "r2", projects: ["demo-other"], retrievedAt: "2026-04-01T00:00:00Z", recordedAt: "2026-04-01T00:00:00Z" }));
  const answers = ["2026-03-31T23:59:59Z", "2026-04-01T00:00:00Z", undefined].map((cutoff) => log.judge(ask(cutoff === undefined ? {} : { cutoff })).revision?.revision);
  assert.deepEqual(answers, ["r1", "r1", "r1"]);
  assert.deepEqual(log.placesOf("synthetic-prices", "demo-gefi"), [BUCKET]);
  assert.throws(() => (log.revisionAt("synthetic-prices", NOW, null)!.projects as string[]).push("demo-gefi"), TypeError);
});

test("a result falls with any of its inputs", () => {
  const request = ask({ datasetId: "synthetic-report" });
  const log = derived();
  const before = log.judge(request);
  assert.equal(before.outcome, "needs_admission");
  assert.deepEqual([before.withheldInputs, before.validUntil], [true, NOW], "no date that belongs to a right the project may not know of");
  assert.deepEqual(log.dependents({ datasetId: "synthetic-secret", revision: "r1" }, "demo-gefi"), []);
  assert.equal(log.dependents({ datasetId: "synthetic-secret", revision: "r1" }, null).length, 1, "the host sees all");
  assert.deepEqual(before.lineage, [{ datasetId: "synthetic-prices", revision: "r1" }], "the other project's input is not named");
  assert.deepEqual(log.dependents({ datasetId: "synthetic-prices", revision: "r1" }, "demo-gefi"), [{ datasetId: "synthetic-report", revision: "r1" }]);
  log.decide(right("prices", "rag", { decision: "denied", decidedAt: "2026-02-01T00:00:00Z" }));
  const after = log.judge(request);
  assert.deepEqual(after.refusals, [{ code: "right_denied", right: "rag", subject: { datasetId: "synthetic-prices", revision: "r1" } }]);
  assert.notEqual(before.permissionDigest, after.permissionDigest, "a receipt for the old permissions no longer fits");
  const hidden = derived();
  hidden.revoke({ datasetId: "synthetic-secret" });
  const answer = hidden.judge(request);
  assert.deepEqual(answer.refusals, [{ code: "input_refused", right: null, subject: null }]);
  assert.ok(!JSON.stringify(answer).includes("secret"));
});

test("another project gets the answer for a dataset that does not exist", () => {
  const log = prepared();
  const strip = ({ request: _request, ...answer }: Judgement): unknown => answer;
  assert.deepEqual(strip(log.judge(ask({ project: "demo-other" }))), strip(log.judge(ask({ datasetId: "synthetic-none", project: "demo-other" }))));
  assert.deepEqual([log.heldBy(BUCKET, "demo-other"), log.heldBy(BUCKET, "demo-gefi").length], [[], 1]);
});

test("the inventory confirms the place and its jurisdiction, and adds only refusals", async () => {
  const cloud = demoCloud();
  const { snapshot } = await scan({ cloud, scope: scopeA() });
  const history = new History({ store: new MemoryStore(), maxAgeMs: 3_600_000 });
  history.append(snapshot);
  const clock = fixedClock();
  const storage = storageFrom(history, clock);
  const { ref } = find(snapshot, "d1_database");
  assert.deepEqual(storage(ref), { status: "present", jurisdiction: "eu" });
  assert.deepEqual(storage(BUCKET), { status: "unknown", jurisdiction: null });
  clock.at = EPOCH + 3_600_001;
  assert.equal(storage(ref).status, "expired");
  for (const [fact, expected] of [[PRESENT, []], [{ status: "present", jurisdiction: "us" }, ["storage_jurisdiction_differs"]], [{ status: "present", jurisdiction: null }, ["storage_jurisdiction_differs"]],
    [{ status: "expired", jurisdiction: "eu" }, ["storage_unverified"]], [{ status: "absent", jurisdiction: null }, ["storage_unverified"]]] as const) {
    assert.deepEqual(codes(prepared(() => fact).judge(ask())), expected);
  }
});

test("records that contradict themselves or the log are refused", () => {
  const log = prepared();
  const bad = (change: () => unknown, code: string, why: string): void => { assert.throws(change, { code }, why); };
  bad(() => log.add(dataset("prices", { contentDigest: "c".repeat(64) })), "conflict", "same revision, other bytes");
  bad(() => log.add(dataset("prices", { contentDigest: null })), "conflict", "a digest cannot be taken back");
  bad(() => log.add(dataset("prices", { revision: "r0", retrievedAt: "2026-01-01T00:00:00Z" })), "stale", "older than the current revision");
  bad(() => log.add(dataset("x", { recordedAt: "2026-07-01T00:00:00Z" })), "invalid", "from the future");
  bad(() => log.add(dataset("x", { vintage: "2026-01-05T00:00:00Z" })), "invalid", "published after it was fetched");
  bad(() => log.add(dataset("x", { retainUntil: "2026-02-30T00:00:00Z" })), "invalid", "no such day");
  bad(() => log.add(dataset("x", { jurisdictions: [] })), "invalid", "an empty list is neither `any` nor unknown");
  const from = (revision: string, extra = {}) => dataset("x", { transformations: [{ id: "t", version: "1", codeDigest: "b".repeat(64), inputs: [{ datasetId: "synthetic-prices", revision }] }], ...extra });
  bad(() => log.add(from("r9")), "invalid", "unknown input");
  bad(() => log.add(from("r1", { vintage: "2025-01-01T00:00:00Z" })), "invalid", "claims to be older than its input");
  bad(() => log.add(from("r1", { vintage: null })), "invalid", "hides the vintage of its input");
  bad(() => log.decide(right("prices", "rag", { basis: "bucket_access" as RightsRecord["basis"] })), "invalid", "access is not a basis");
  bad(() => log.decide(right("none", "rag")), "invalid", "right for a revision that is not on record");
  bad(() => log.judge(ask({ use: "toString" as Use })), "invalid", "not a use");
  assert.equal(log.judge(ask()).outcome, "needs_admission", "the refused records changed nothing");
  const pending = register();
  pending.add(dataset("prices", { contentDigest: null }));
  pending.add(dataset("prices"));
  assert.notEqual(pending.judge(ask()).revision?.contentDigest, null, "a missing digest is filled in once");
});

test("a real dataset cannot be written as a fixture", () => {
  assert.throws(() => sourceRevision({ ...dataset("x"), datasetId: "real-prices" }, YEAR), { code: "denied" });
});

test("the crosswalk fixture is current, synthetic and answers as written", () => {
  const stored = JSON.parse(readFileSync(new URL("./gefi/crosswalk.synthetic.json", import.meta.url), "utf8")) as Crosswalk;
  assert.deepEqual(stored, JSON.parse(JSON.stringify(crosswalk())));
  assert.ok(stored.synthetic && stored.datasets.every((item) => item.datasetId.startsWith("synthetic-")));
  assert.deepEqual(stored.cases.map((item) => [item.request.datasetId.slice(10), item.revision, item.codes.join()]), [
    ["prices", "r1", ""], ["prices", "r2", "right_absent,right_absent,right_absent,specialist_not_approved"], ["prices", null, "no_revision_by_cutoff"], ["prices", "r1", "right_absent,specialist_not_approved"],
    ["prices", "r1", "right_absent,specialist_not_approved"], ["prices", "r1", "jurisdiction_not_covered"], ["prices", "r1", "specialist_not_approved"], ["features", "r1", ""],
    ["features", "r1", "right_absent,specialist_not_approved,right_absent,specialist_not_approved,right_absent,specialist_not_approved"],
    ["unreviewed", "r1", "right_absent,right_absent,right_absent,specialist_not_approved"], ["other-team", null, "dataset_unknown"], ["missing", null, "dataset_unknown"],
  ]);
});

const python = process.env["KNOWLEDGE_PYTHON"] ?? "";
test("the knowledge store refuses the same cases", { skip: python === "" ? "not_run: KNOWLEDGE_PYTHON names no interpreter" : false }, () => {
  const random = seeded(11);
  const pick = <T>(items: readonly T[]): T => items[Math.floor(random() * items.length)] as T;
  const cases = Array.from({ length: 400 }, () => {
    const log = register();
    const source = dataset("prices");
    log.add(source);
    const rights: RightsRecord[] = [];
    for (const kind of RIGHTS) {
      if (random() < 0.1) continue;
      rights.push(right("prices", kind as Right, { decision: random() < 0.8 ? "granted" : pick(["denied", "unknown"] as const), expiresAt: random() < 0.9 ? YEAR : pick(["2026-05-31T23:59:59Z", NOW]) }));
    }
    for (const entry of rights) log.decide(entry);
    const revoked = random() < 0.1;
    if (revoked) log.revoke({ datasetId: source.datasetId });
    const use = pick(Object.keys(RIGHTS_FOR) as Use[]);
    return { source: sourceRevision(source, YEAR), rights: rights.map(rightsDecision), revoked, use, ours: codes(log.judge(ask({ use, specialist: null }))) };
  });
  const run = spawnSync(python, [fileURLToPath(new URL("./gefi/admission_check.py", import.meta.url))], { input: JSON.stringify({ now: NOW, cases: cases.map(({ ours: _ours, ...rest }) => rest) }), encoding: "utf8" });
  assert.equal(run.status, 0, run.stderr);
  const { requires, answers } = JSON.parse(run.stdout) as { requires: unknown; answers: string[][] };
  assert.deepEqual(requires, RIGHTS_FOR);
  const named = (problem: string): string => (problem === "source_revoked" ? "revoked" : problem.replace(/^right_(\w+?)_(\w+)$/u, "right_$1:$2"));
  for (const [index, answer] of answers.entries()) assert.deepEqual(cases[index]!.ours, answer.map(named).sort());
  const refused = answers.filter((answer) => answer.length > 0).length;
  assert.ok(refused > 50 && refused < 350, "both outcomes occur");
});
