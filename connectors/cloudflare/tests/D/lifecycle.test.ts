// The tools that plan, change settings, move traffic step by step, go back, and stop. integration: mock
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { digest } from "../../plans/core.ts";
import type { JsonObject } from "../../plans/core.ts";
import { FAMILIES } from "../../release/families.ts";
import { FileStore, Journal, MemoryStore } from "../../release/journal.ts";
import type { Part } from "../../release/connector.ts";
import { refuses } from "./helpers.ts";
import { stack, why } from "./stack.ts";
import type { Alias, Stack } from "./stack.ts";

const data = (result: unknown): any => (result as { data: unknown }).data;
const gaps = (result: unknown): any => (result as { coverage?: { gaps: string[] } }).coverage?.gaps ?? JSON.stringify(result);
const UPLOAD = "release.post.versions";
const MOVE = "release.post.deployments";

/** One wanted state for each family, and the one command that brings it about. */
const SETTINGS: readonly [Alias, JsonObject, string, JsonObject][] = [
  ["queue-a", { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 5 }, "storage_change.patch.queues", { queue_name: "queue-a", settings: { message_retention_period: 604_800, delivery_delay: 5 } }],
  ["kv-a", { name: "cache-b" }, "storage_change.put.kv", { title: "cache-b" }],
  ["dns-www", { type: "CNAME", name: "www.zone-a.example", content: "worker-a.example", ttl: 120, proxied: true }, "edge_change.patch.dns", { content: "worker-a.example", ttl: 120, proxied: true }],
  ["route-a", { pattern: "zone-a.example/v2/*", worker: "worker-a" }, "release.put.routes", { pattern: "zone-a.example/v2/*", script: "worker-a" }],
  ["worker-a", { observability: true, logpush: true }, "release.patch.script_settings", { observability: { enabled: true }, logpush: true }],
];
const IN: Record<string, string> = { "queue-a": "queues", "kv-a": "kv", "dns-www": "dns", "route-a": "routes", "worker-a": "script_settings" };
const bodyOf = (s: Stack, alias: Alias): JsonObject => s.collections.get(IN[alias]!)!.find((r) => r.account === s.place.accountId && s.inventory && JSON.stringify(r.body) !== "" && (alias === "worker-a" ? r.id === "worker-a" : alias === "dns-www" ? r.body["name"] === "www.zone-a.example" : true))!.body as JsonObject;

test("cf_apply changes a setting of each family with one command and reads it back", async () => {
  assert.equal(SETTINGS.length, Object.keys(FAMILIES).length);
  for (const [alias, desired, operation, sent] of SETTINGS) {
    const s = stack();
    const [part] = s.publish(s.setting(alias, desired)) as [Part];
    const before = String(s.book.document(part.planDigest)!["base_state_digest"]);
    assert.equal(why(await s.apply(part, "approval-none")), "denied/approval_required", alias);
    const done = await s.apply(part, s.approve(part));
    // Resolvers may hold the old record for a while, so this one is finished by the host later.
    const slow = alias === "dns-www";
    assert.equal(why(done), slow ? "partial" : "ok", alias);
    assert.deepEqual(data(done), { jobRef: part.jobRef, state: slow ? "verifying" : "succeeded", beforeDigest: before });
    if (slow) {
      assert.deepEqual(gaps(done), ["propagation_pending"]);
      assert.equal(await s.book.settle(part.planDigest), "propagation_pending");
      s.pass(301);
    }
    assert.equal(await s.book.settle(part.planDigest), "match");
    assert.equal(await s.book.settle(part.planDigest), "match");
    assert.deepEqual(s.effects(), [operation]);
    const body = bodyOf(s, alias);
    for (const [key, value] of Object.entries(sent)) assert.deepEqual(body[key], value, `${alias} ${key}`);
    const file = s.book.evidence(part.planDigest)! as any;
    assert.equal(file.complete, true);
    assert.equal(file.steps[0].observed, before);
    assert.match(file.approval.approvalId, /^approval-/);
    s.ledger.journal.verify("demo-gefi");
  }
});

test("cf_apply sends nothing twice, and nothing at all when somebody was faster", async () => {
  const s = stack();
  const [part] = s.publish(s.setting("queue-a", SETTINGS[0]![1])) as [Part];
  const approval = s.approve(part);
  const first = await s.apply(part, approval);
  assert.deepEqual(data(await s.apply(part, approval)), data(first));
  assert.equal((await s.apply(part, approval, 2)).status, "error");
  assert.equal(s.effects().length, 1);

  // The host's snapshot is old, so only the read inside the call can see the other change.
  const late = stack();
  const [plan] = late.publish(late.setting("queue-a", SETTINGS[0]![1])) as [Part];
  const right = late.approve(plan);
  late.freeze();
  const queue = late.own("queues", String(late.collections.get("queues")!.find((r) => r.account === late.place.accountId)!.id));
  queue.body = { ...queue.body, settings: { message_retention_period: 60, delivery_delay: 0 } };
  assert.equal(why(await late.apply(plan, right)), "stale/source_changed");
  assert.deepEqual(late.effects(), []);
  assert.equal(late.book.report(plan.planDigest)!.state, "failed");
});

test("changes that need their own safeguard are refused before there is anything to approve", () => {
  const s = stack();
  const db = s.world;
  const change = (over: object) => s.wanted([{ ref: "ref-db", desired: null, ...over } as never]);
  const { from, to, ...rest } = { from: 3, to: 4, journalDigest: db.journals["ref-db"]!.prefixes[4]!, pending: [{ name: db.journals["ref-db"]!.migrations[3]!.name, digest: db.journals["ref-db"]!.migrations[3]!.digest }] };
  refuses("migration_not_through_connector", () => s.publish(change({ kind: "d1_database", action: "migrate", desired: { from, to, ...rest } })));
  refuses("secret_not_through_connector", () => s.publish(change({ ref: "ref-secret", kind: "worker_secret", action: "rotateSecret", desired: { worker: "ref-a", name: "SIGNING_SEED", vaultRef: "ref-vault", vaultVersion: 2 } })));
  refuses("removal_not_through_connector", () => s.publish(change({ ref: "ref-dns-old", kind: "dns_record", action: "retire" })));
  refuses("security_rule_not_through_connector", () => s.publish(change({ ref: "ref-tls", kind: "zone_setting", action: "update", desired: { setting: "min_tls_version", value: "1.3" } })));
  refuses("security_rule_not_through_connector", () => s.publish(change({ ref: "ref-access", kind: "access_app", action: "update", desired: { name: "admin", hostname: "admin.demo.example", policies: [] } })));
  refuses("connector_plan_unsupported", () => s.publish(change({ kind: "d1_database", action: "update", desired: { readReplication: "auto" } })));
});

test("cf_apply does not take a release, and cf_deploy no setting", async () => {
  const s = stack();
  const [release, second] = s.publish() as [Part, Part];
  s.approve(second);
  assert.equal(why(await s.apply(release, s.approve(release))), "denied/policy_denied");
  const t = stack();
  const [part] = t.publish(t.setting("kv-a", { name: "cache-b" })) as [Part];
  const approval = t.approve(part);
  assert.equal(why(await t.call("cf_deploy", { planDigest: part.planDigest, bundleDigest: digest("x"), approvalRef: approval, idempotencyKey: "key-000000000000001" })), "denied/policy_denied");
  assert.deepEqual([...s.effects(), ...t.effects()], []);
});

test("a DNS record that changed again while resolvers held the old one is not called done", async () => {
  const s = stack();
  const [part] = s.publish(s.setting("dns-www", SETTINGS[2]![1])) as [Part];
  assert.equal(await s.book.settle(part.planDigest), "not_applied");
  assert.equal(await s.book.settle(digest("unknown")), "not_applied");
  await s.apply(part, s.approve(part));
  const record = s.collections.get("dns")!.find((r) => r.body["name"] === "www.zone-a.example")!;
  record.body = { ...record.body, content: "elsewhere.example" };
  s.pass(301);
  assert.equal(await s.book.settle(part.planDigest), "readback_differs");
  assert.equal(s.book.report(part.planDigest)!.state, "failed");
  assert.equal(s.effects().length, 1);
});

test("a lost answer to a setting is settled by reading, and the next change can follow", async () => {
  const s = stack({ faults: [{ kind: "lost_acknowledgement", operation: "storage_change.patch.queues" }] });
  const [part] = s.publish(s.setting("queue-a", SETTINGS[0]![1])) as [Part];
  assert.equal(why(await s.apply(part, s.approve(part))), "ok");
  assert.equal(s.book.report(part.planDigest)!.state, "verified");
  assert.deepEqual(s.ledger.stepsOf(part.planDigest).map((item) => item.state), ["done"]);
  const [next] = s.publish(s.setting("queue-a", { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 1 })) as [Part];
  const right = s.approve(next);
  assert.equal(why(await s.apply(next, right)), "ok");
  assert.equal(s.effects().length, 2);
});

test("a setting that the provider applied by half is not called done, and the environment stays closed", async () => {
  const s = stack({ faults: [{ kind: "partial_apply", operation: "storage_change.patch.queues" }] });
  const [part] = s.publish(s.setting("queue-a", { name: "queue-z", retentionSeconds: 604_800, deliveryDelaySeconds: 9 })) as [Part];
  assert.equal(why(await s.apply(part, s.approve(part))), "unknown_effect/mutation_outcome_unknown");
  const [next] = s.publish(s.setting("kv-a", { name: "cache-b" })) as [Part];
  assert.equal((await s.apply(next, s.approve(next))).status, "error");
  assert.equal(s.effects().length, 1);
});

test("a change that a rule refuses is not reported as a change made by somebody else", async () => {
  const s = stack();
  const [part] = s.publish(s.setting("queue-a", { name: "queue-a", retentionSeconds: 60, deliveryDelaySeconds: 0 })) as [Part];
  const right = s.approve(part);
  assert.equal(why(await s.apply(part, right)), "denied/policy_denied");
  assert.equal(why(await s.apply(part, right)), "denied/policy_denied", "and again");
  assert.deepEqual(s.effects(), []);
  assert.deepEqual(data(await s.call("cf_validate", { planDigest: part.planDigest })).blockers, ["data_recovery_plan_missing"]);
});

// Releases in steps ----------------------------------------------------------------------------------------------------

async function plans(s: Stack, traffic: readonly number[]): Promise<Part[]> {
  const parts: Part[] = [];
  for (const line of s.book.draft(s.request(s.releaseOf(traffic)), 7200, s.extras)) {
    const done = await s.call("cf_plan", line);
    assert.equal(why(done), "ok");
    const { planDigest } = data(done);
    parts.push({ planDigest, ref: line.ref, bundleDigest: String(s.book.document(planDigest)!["artifact_digest"]), jobRef: "" });
  }
  return parts;
}

test("from cf_plan to a verified release of two Workers in steps, across a new process for every call", async () => {
  const folder = mkdtempSync(join(tmpdir(), "gefi-d-"));
  try {
    const s = stack({ store: new FileStore(folder) });
    const parts = await plans(s, [10, 100]);
    const checked = await s.call("cf_validate", { planDigest: parts[0]!.planDigest });
    assert.equal(why(checked), "partial");
    assert.deepEqual([data(checked).valid, data(checked).blockers, gaps(checked)], [true, [], ["compared_with_snapshot"]]);
    const approvals = parts.map((part) => s.approve(part, 3600));
    let jobRef = "";
    for (const [index, part] of parts.entries()) {
      const worker = index === 0 ? "worker-a" as const : "worker-b" as const;
      s.restart();
      const first = await s.deploy(part, approvals[index]!, 1);
      assert.deepEqual(gaps(first), ["health_not_checked", "traffic_steps_left"], why(first));
      assert.deepEqual(s.serves(worker).map((item) => item.percentage), [10, 90]);
      const sent = s.effects().length;
      assert.equal(why(await s.deploy(part, approvals[index]!, 2)), "conflict/in_progress"); // Not before it is healthy.
      assert.equal(s.effects().length, sent);
      s.restart();
      s.pass(300);
      assert.equal(await s.healthy(part), "match");
      s.restart();
      const last = await s.deploy(part, approvals[index]!, 3);
      assert.deepEqual(gaps(last), ["health_not_checked"], why(last));
      ({ jobRef } = data(last));
      assert.deepEqual(s.serves(worker).map((item) => item.percentage), [100]);
      assert.equal(await s.healthy(part), "match");
    }
    assert.deepEqual(s.effects(), [UPLOAD, MOVE, MOVE, UPLOAD, MOVE, MOVE]);
    const job = data(await s.job(jobRef));
    assert.equal(job.state, "succeeded");
    assert.deepEqual(job.steps.map((item: any) => `${item.name} ${item.state}`), [0, 1].flatMap((n) => ["upload", "traffic_10", "traffic_100"].map((step) => `change_${n}_${step} succeeded`)));
    assert.match(job.verificationRef, /^ref_/);

    // The file of one change names everything between the approval and the state that was read back.
    const file = s.book.evidence(parts[0]!.planDigest)! as any;
    const document = s.book.document(parts[0]!.planDigest)! as any;
    assert.equal(digest(document), parts[0]!.planDigest);
    assert.equal(file.release, document.release.digest);
    assert.equal(file.journalJob, s.book.report(parts[0]!.planDigest)!.job);
    assert.equal(file.sourceSha, s.world.release.source_sha);
    assert.equal(file.artifactDigest, document.artifact_digest);
    assert.equal(file.approval.approvalId, approvals[0]);
    assert.deepEqual(file.steps.map((item: any) => item.observed), document.steps.map((item: any) => item.state_digest));
    assert.equal(file.steps[0].body, document.steps[0].body_digest);
    assert.ok(file.steps.every((item: any) => /^[0-9a-f]{64}$/.test(item.readBack)));
    assert.deepEqual([file.complete, file.unresolved, file.claims.live], [true, [], false]);
  } finally {
    rmSync(folder, { recursive: true });
  }
});

/** A release of one step for each Worker that is fully verified, and a version to go back to. */
async function released(): Promise<{ s: Stack; old: string }> {
  const s = stack();
  const old = s.old("worker-a");
  for (const worker of ["worker-a", "worker-b"] as const) s.book.trust(s.old(worker), { source_sha: "a".repeat(40), manifest_digest: digest("older release") });
  const parts = s.publish() as [Part, Part];
  const approvals = parts.map((part) => s.approve(part));
  for (const [index, part] of parts.entries()) {
    assert.equal(why(await s.deploy(part, approvals[index]!)), "partial");
    assert.equal(await s.healthy(part), "match");
  }
  return { s, old };
}
/** A person looked at what the newer code did to the data. Without this the rollback is refused. */
const DATA_PLAN = digest("data plan");
const back = (s: Stack, version: string) => s.wanted([{ ref: s.refs["worker-a"], kind: "worker", action: "rollback", desired: { worker: "worker-a", version } }]);

test("cf_rollback restores the earlier version with an approval of its own, and claims nothing about data", async () => {
  const { s, old } = await released();
  const [part] = s.publish(back(s, old), null, DATA_PLAN) as [Part];
  assert.equal(s.book.document(part.planDigest)!["version_ref"], old);
  assert.equal(why(await s.rollback(part, old, "approval-1")), "denied/approval_mismatch");
  const approval = s.approve(part);
  assert.equal(why(await s.rollback(part, s.old("worker-b"), approval)), "denied/approval_mismatch");
  const before = s.effects().length;
  const done = await s.rollback(part, old, approval, 2);
  assert.equal(why(done), "partial");
  assert.deepEqual([data(done).restoredVersion, data(done).blockers, gaps(done)], [old, [], ["health_not_checked", "data_not_restored"]]);
  assert.deepEqual(s.effects().slice(before), [MOVE]);
  assert.equal(s.old("worker-a"), old);
  // The new release answers here, so this is not the version that was asked for.
  assert.equal(await s.healthy(part), "version_mismatch");
});

test("a release that failed its health check is repaired by a rollback that names it", async () => {
  const s = stack();
  const old = s.old("worker-a");
  const release = { source_sha: "a".repeat(40), manifest_digest: digest("older release") };
  s.book.trust(old, release);
  const [a, b] = s.publish(s.releaseOf([10, 100])) as [Part, Part];
  const first = s.approve(a);
  s.approve(b);
  await s.deploy(a, first);
  assert.equal(await s.book.confirm(a.planDigest, { ok: false }), "readback_not_ok");
  assert.equal(why(await s.deploy(a, first, 2)), "denied/policy_denied");
  // Without naming the failed job, nobody gets the environment.
  const [stranger] = s.publish(back(s, old), null, DATA_PLAN) as [Part];
  assert.equal(why(await s.rollback(stranger, old, s.approve(stranger))), "denied/policy_denied");
  const [part] = s.publish(back(s, old), s.book.report(a.planDigest)!.job, DATA_PLAN) as [Part];
  assert.equal(why(await s.rollback(part, old, s.approve(part))), "partial");
  assert.deepEqual(s.serves("worker-a").map((item) => item.percentage), [100]);
  assert.equal(await s.book.confirm(part.planDigest, { ok: true, release }), "match");
  assert.deepEqual([s.book.report(part.planDigest)!.state, s.book.report(a.planDigest)!.reason], ["verified", "recovered"]);
  assert.deepEqual(s.effects(), [UPLOAD, MOVE, MOVE]);
});

test("a rollback that does not fit is refused with its blockers, and nothing is sent", async () => {
  const s = stack();
  const versions = s.inventory.versions(s.refs["worker-a"]);
  assert.deepEqual(data(await s.call("cf_validate", { planDigest: (s.publish(back(s, versions[1]!.version)) as [Part])[0].planDigest })).blockers.includes("data_recovery_plan_missing"), true);
  const target = versions[1]!.version; // Never found healthy by anybody.
  const [part] = s.publish(back(s, target), null, DATA_PLAN) as [Part];
  const checked = data(await s.call("cf_validate", { planDigest: part.planDigest }));
  assert.equal(checked.valid, false);
  assert.ok(checked.blockers.includes("rollback_version_never_verified"));
  assert.equal(why(await s.rollback(part, target, s.approve(part))), "denied/policy_denied");
  assert.deepEqual(s.effects(), []);
});

test("cf_job stops a release between two steps, for good", async () => {
  const s = stack();
  const [a, b] = s.publish(s.releaseOf([10, 100])) as [Part, Part];
  const first = s.approve(a);
  s.approve(b);
  await s.deploy(a, first);
  await s.healthy(a);
  const stopped = data(await s.job(a.jobRef, "stop"));
  assert.equal(stopped.state, "stopped");
  assert.deepEqual(stopped.steps.map((item: any) => item.state), ["succeeded", "succeeded", "stopped", "stopped", "stopped", "stopped"]);
  assert.equal((await s.deploy(a, first, 2)).status, "error");
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);
  // A job that was stopped before it began cannot begin.
  const t = stack();
  const [c, d] = t.publish() as [Part, Part];
  t.approve(d);
  const right = t.approve(c);
  // The ledger knows a job from its reservation on. Before that it is as unknown as one that never was.
  for (const jobRef of [c.jobRef, d.jobRef, "ref-unknown"]) assert.equal(why(await t.job(jobRef, "stop")), "denied/policy_denied");
  await t.reserve(c);
  assert.equal(data(await t.job(d.jobRef, "stop")).state, "stopped");
  assert.equal(why(await t.deploy(c, right)), "denied/policy_denied");
  assert.deepEqual(t.effects(), []);
});

test("cf_plan gives a plan only for a state that the host put there", async () => {
  const s = stack();
  const [line] = s.book.draft(s.request(s.setting("kv-a", { name: "cache-b" })), 300) as [any];
  for (const over of [{ desiredDigest: digest("x") }, { baseDigest: digest("x") }, { action: "configure" }, { ref: s.refs["queue-a"] }]) {
    assert.equal(why(await s.call("cf_plan", { ...line, ...over })), "stale/plan_changed", JSON.stringify(over));
  }
  const made = data(await s.call("cf_plan", line));
  assert.deepEqual([made.risk, made.requiredGrant, made.recoveryRef], ["low", "D", null]);
  assert.equal(data(await s.call("cf_plan", line)).planDigest, made.planDigest);
  s.pass(301);
  assert.notEqual(data(await s.call("cf_plan", line)).planDigest, made.planDigest);
  const kv = s.own("kv", s.profile.resources.find((r) => r.alias === "kv-a")!.id);
  kv.body = { ...kv.body, title: "other" };
  s.pass(301);
  assert.equal(why(await s.call("cf_plan", line)), "stale/source_changed");
  assert.deepEqual(s.effects(), []);
});

test("every step needs the exact state, the exact body and a living approval", async () => {
  // Somebody moves the traffic during the soak.
  const s = stack();
  const [a, b] = s.publish(s.releaseOf([10, 100])) as [Part, Part];
  const first = s.approve(a);
  s.approve(b);
  await s.deploy(a, first);
  await s.healthy(a);
  const list = s.collections.get("deployments")!;
  const now = list.at(-1)!;
  list.push({ ...now, id: "other", body: { ...now.body, id: "other", created_on: new Date(s.provider.now() + 1000).toISOString(), versions: [...(now.body["versions"] as any[])].map((item, index) => ({ ...item, percentage: index === 0 ? 50 : 50 })) } });
  assert.equal(why(await s.deploy(a, first, 2)), "stale/source_changed");
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);

  for (const end of ["expire", "withdraw", "halt"] as const) {
    const t = stack();
    const [c, d] = t.publish(t.releaseOf([10, 100])) as [Part, Part];
    const right = t.approve(c);
    t.approve(d);
    await t.deploy(c, right);
    await t.healthy(c);
    if (end === "expire") t.pass(901);
    else if (end === "withdraw") t.withdraw(d); // The approval of the other Worker counts as well.
    else {
      t.keep();
      t.ledger.engageHalt();
    }
    assert.equal((await t.deploy(c, right, 2)).status, "error", end);
    assert.deepEqual(t.effects(), [UPLOAD, MOVE], end);
  }
});

test("two calls at the same moment do the work of one", async () => {
  const s = stack();
  const [a, b] = s.publish(s.releaseOf([10, 100])) as [Part, Part];
  const first = s.approve(a);
  s.approve(b);
  const both = await Promise.all([s.deploy(a, first, 1), s.deploy(a, first, 2)]);
  assert.deepEqual(both.map(why).sort(), ["denied/policy_denied", "partial"]);
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);
});

test("one call changes one resource, also when the approvals for the whole release are there", async () => {
  const s = stack();
  const parts = s.publish([...s.setting("queue-a", { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 5 }), ...s.setting("kv-a", { name: "cache-b" })]);
  const approvals = parts.map((part) => s.approve(part, 3600));
  await s.reserve(parts[0]!);
  assert.equal(why(await s.apply(parts[1]!, approvals[1]!)), "denied/policy_denied"); // Out of order. The ledger says so first.
  assert.deepEqual(s.effects(), []);
  assert.equal(why(await s.apply(parts[0]!, approvals[0]!)), "ok");
  assert.equal(s.effects().length, 1);
  assert.equal(why(await s.apply(parts[1]!, approvals[1]!, 2)), "ok");
  assert.equal(s.effects().length, 2);
});

test("a person stops the release while a call is at work: the command that is out stays, and nothing follows it", async () => {
  const s = stack();
  const parts = s.publish(s.releaseOf([10, 100]));
  const approvals = parts.map((part) => s.approve(part, 3600));
  const before = s.old("worker-a");
  const push = s.uploads.push.bind(s.uploads);
  s.uploads.push = (...items) => (s.book.stop(parts[0]!.planDigest), push(...items));
  const done = await s.deploy(parts[0]!, approvals[0]!);
  assert.notEqual(done.status, "ok");
  assert.deepEqual([s.effects(), s.old("worker-a")], [["release.post.versions"], before]);
  assert.equal(s.book.report(parts[0]!.planDigest)!.state, "halted");
  assert.notEqual((await s.deploy(parts[0]!, approvals[0]!, 2)).status, "ok");
  assert.equal(s.effects().length, 1);
});

/** A release goes wrong at its first step and is taken back. The upload of the bad version stays the newest one. */
async function tookBack(options: Parameters<typeof stack>[0] = {}): Promise<{ s: Stack; old: string }> {
  const s = stack(options);
  const old = s.old("worker-a");
  s.book.trust(old, { source_sha: "a".repeat(40), manifest_digest: digest("older release") });
  const parts = s.publish(s.releaseOf([10, 100]));
  const approvals = parts.map((part) => s.approve(part));
  assert.equal(why(await s.deploy(parts[0]!, approvals[0]!)), "partial");
  assert.equal(await s.book.confirm(parts[0]!.planDigest, { ok: false }), "readback_not_ok");
  const [repair] = s.publish(s.wanted([{ ref: s.refs["worker-a"], kind: "worker", action: "rollback", desired: { worker: "worker-a", version: old } }]), s.book.report(parts[0]!.planDigest)!.job, digest("data plan")) as [Part];
  assert.equal(why(await s.rollback(repair, old, s.approve(repair))), "partial");
  assert.equal(await s.book.confirm(repair.planDigest, { ok: true, release: { source_sha: "a".repeat(40), manifest_digest: digest("older release") } }), "match");
  assert.equal(s.old("worker-a"), old);
  s.pass(1);
  return { s, old };
}

test("after a rollback the Worker can be released again, because the version that was given up had the same bindings", async () => {
  const { s, old } = await tookBack();
  s.restart(); // Where an upload took its bindings from is in the store.
  const parts = s.publish(s.releaseOf([10, 100]));
  const approvals = parts.map((part) => s.approve(part));
  assert.equal(data(await s.call("cf_validate", { planDigest: parts[0]!.planDigest })).valid, true);
  for (const [index, part] of parts.entries()) {
    for (const step of [1, 2]) {
      assert.equal(why(await s.deploy(part, approvals[index]!, step)), "partial");
      assert.equal(await s.healthy(part), "match");
    }
  }
  assert.notEqual(s.old("worker-a"), old);
  assert.equal(s.book.report(parts[0]!.planDigest)!.state, "verified");
});

test("an upload that somebody else made is not built upon, and validation says so before anybody approves", async () => {
  const { s } = await tookBack();
  const list = s.collections.get("versions")!;
  const newest = list.findLast((r) => r.account === s.place.accountId && r.parent === "worker-a")!;
  const [part] = s.publish(s.releaseOf([10, 100])) as [Part];
  list.push({ ...newest, id: "0f0f0f0f-0000-4000-8000-00000000beef", body: { ...newest.body, id: "0f0f0f0f-0000-4000-8000-00000000beef", number: Number(newest.body["number"]) + 1 } });
  const { valid, blockers } = data(await s.call("cf_validate", { planDigest: part.planDigest }));
  assert.deepEqual([valid, blockers], [false, ["newest_upload_from_elsewhere"]]);
  const all = s.publish(s.releaseOf([10, 100]));
  const approvals = all.map((item) => s.approve(item));
  const sent = s.effects().length;
  assert.equal(why(await s.deploy(all[0]!, approvals[0]!)), "stale/source_changed");
  assert.equal(s.effects().length, sent);
});

test("a second process that holds the job keeps a call out, and a call whose lease is over sends nothing more", async () => {
  const s = stack();
  const parts = s.publish(s.releaseOf([10, 100]));
  const approvals = parts.map((part) => s.approve(part, 3600));
  const now = s.host.clock();
  const release = new Journal(s.host.store).lease(s.book.document(parts[0]!.planDigest) === null ? "" : s.compile(s.releaseOf([10, 100])).planDigest, now, new Date(Date.parse(now) + 40_000).toISOString().replace(".000", ""));
  assert.ok(release !== null);
  assert.equal(why(await s.deploy(parts[0]!, approvals[0]!)), "conflict/in_progress");
  assert.deepEqual(s.effects(), []);
  release();
  // The upload takes longer than the lease.
  const push = s.uploads.push.bind(s.uploads);
  s.uploads.push = (...items) => (s.pass(41), push(...items));
  const late = await s.deploy(parts[0]!, approvals[0]!, 2);
  assert.notEqual(late.status, "ok");
  assert.deepEqual(s.effects(), [UPLOAD]);
  s.uploads.push = push;
  // The next call goes on with the version that is there.
  assert.equal(why(await s.deploy(parts[0]!, approvals[0]!, 3)), "partial");
  assert.deepEqual(s.effects(), [UPLOAD, MOVE]);
});

test("a stored plan that is not what was written is not used", async () => {
  const spoils: readonly ((entry: any) => void)[] = [
    (entry) => { entry.document.max_cost_microusd = 1; },
    (entry) => { entry.body.metadata.bindings = []; },
    (entry) => { entry.body = null; },
    (entry) => { entry.identity.manifest_digest = digest("other"); },
    (entry) => { entry.identity = null; },
    (entry) => { entry.recovers = digest("other"); },
    (entry) => { entry.position = 1 - entry.position; },
    (entry) => { entry.release.reverse(); },
    (entry) => { entry.release = [entry.planDigest]; },
    (entry) => { entry.release = entry.release.map(() => entry.planDigest); },
    (entry) => { entry.release[1 - entry.position] = digest("other"); },
    (entry) => { entry.bundleDigest = digest("other"); },
    (entry) => { entry.jobRef = "ref_other"; },
  ];
  for (const spoil of spoils) {
    const store = new MemoryStore();
    let bad = false;
    const s = stack({ store: { putOnce: (key, value) => store.putOnce(key, value), list: (folder) => store.list(folder), get: (key) => {
      const value = store.get(key);
      if (!bad || value === null || !value.includes('"bundleDigest"')) return value;
      const entry = JSON.parse(value);
      spoil(entry);
      return JSON.stringify(entry);
    } } });
    const parts = s.publish(s.releaseOf([10, 100]));
    const approvals = parts.map((part) => s.approve(part));
    await s.reserve(parts[0]!);
    bad = true;
    s.restart();
    assert.throws(() => s.book.document(parts[0]!.planDigest), { code: "journal_damaged" });
    assert.notEqual((await s.call("cf_deploy", { planDigest: parts[0]!.planDigest, bundleDigest: parts[0]!.bundleDigest, approvalRef: approvals[0]!, idempotencyKey: "key-000000000000001" })).status, "ok");
    assert.deepEqual(s.effects(), []);
  }
});

test("a job of another project or environment is as unknown as one that never was", async () => {
  const s = stack();
  const [part] = s.publish(s.setting("kv-a", { name: "cache-b" })) as [Part];
  const ask = (project: string, env: string, action = "status") => s.book.handlers.cf_job!({ jobRef: part.jobRef, action, env } as never, { context: { project } } as never);
  assert.equal(data(await ask("demo-gefi", "dev")).jobRef ?? part.jobRef, part.jobRef);
  await assert.rejects(ask("demo-two", "dev", "stop"), { reason: "resource_not_assigned" });
  await assert.rejects(ask("demo-gefi", "prod", "stop"), { reason: "resource_not_assigned" });
  assert.equal(why(await s.apply(part, s.approve(part))), "ok"); // Nobody has stopped it.
});

test("a resource that is only listed is found by its identifier, on any page, and never replaced by its neighbour", async () => {
  const family = FAMILIES["kv_namespace.update"]!;
  const lists = (...pages: string[][]) => ({ gateway: { list: async (_: string, __: unknown, { cursor }: { cursor?: string }) => {
    const at = Number(cursor ?? 0);
    return { items: pages[at]!.map((id) => ({ id, title: `name-${id}` })), coverage: { complete: at === pages.length - 1, nextCursor: at === pages.length - 1 ? null : String(at + 1), gaps: [] } };
  } } }) as never;
  assert.deepEqual(await family.read(lists(["a", "b"], ["c", "d"]), { nativeId: "d" } as never), { id: "d", title: "name-d" });
  await assert.rejects(family.read(lists(["a", "b"]), { nativeId: "d" } as never), { reason: "provider_not_found" });
});

test("with two valid approvals for one plan, the evidence names the one that was used", async () => {
  const s = stack();
  const [part] = s.publish(s.setting("kv-a", { name: "cache-b" })) as [Part];
  const [used] = [s.approve(part), s.approve(part)];
  assert.equal(why(await s.apply(part, used!)), "ok");
  assert.equal((s.book.evidence(part.planDigest) as any).approval.approvalId, used);
});

test("cf_validate judges a setting of each family, although only a Worker has uploads", async () => {
  for (const [alias, desired] of SETTINGS) {
    const s = stack();
    const [part] = s.publish(s.setting(alias, desired)) as [Part];
    const checked = await s.call("cf_validate", { planDigest: part.planDigest });
    assert.deepEqual([data(checked)?.valid, data(checked)?.blockers], [true, []], `${alias} ${why(checked)}`);
  }
});
