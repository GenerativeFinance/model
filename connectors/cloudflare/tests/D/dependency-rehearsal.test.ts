import assert from "node:assert/strict";
import { test } from "node:test";
import { digest, later, type JsonObject } from "../../plans/core.ts";
import { validatePlan } from "../../plans/validate.ts";
import { World } from "../../release/certification/world.ts";
import { NotAsked } from "../../release/provider.ts";
import { proposeRecovery, reviewRecovery } from "../../release/recovery.ts";
import { DB, QUEUE, ORDER, SCOPE, rehearse, request } from "./dependency-rehearsal.ts";
import { stack, why } from "./stack.ts";

test("binding changes are inferred and compared consistently through every persistence and provider boundary", async () => {
  const report = await rehearse();
  assert.deepEqual(report.interpretation, { matched: 24, cases: 24, order: ORDER });
  assert.equal(report.cases, 2 * (report.persistenceBoundaries + report.executionBoundaries.length));
  assert.ok(report.persistenceBoundaries > 20);
  assert.deepEqual([...new Set(report.executionBoundaries)].sort(), ["health", "refresh", "send"]);
  assert.ok(report.outcomes.persistence.held > 0);
  assert.ok(report.outcomes.execution.held > 0);
  assert.equal(report.duplicateIntents, 0);
});

test("a changed binding invalidates a reviewed plan, even when its visible values look the same", () => {
  const world = new World();
  const plan = world.plan(world.releaseOf([100]));
  const checked = validatePlan(plan, world.cloud, world.policy, world.now, world.preflights());
  assert.equal(checked.valid, true);
  assert.equal(world.run(plan).waiting, "approval_missing");
  world.cloud.meddle("ref-queue", {});
  const changed = validatePlan(plan, world.cloud, world.policy, world.now, world.preflights());
  assert.notEqual(changed.currentDigest, checked.currentDigest);
  assert.deepEqual(changed.blockers, [{ change: "ref-a", code: "dependency_changed" }]);
  const report = world.run(plan, world.approve(plan));
  assert.equal(report.reason, "dependency_changed");
  assert.equal(world.cloud.commands, 0);
});

test("a prerequisite moving after readback prevents traffic and retains the environment after upload", () => {
  const world = new World();
  const plan = world.plan(request(world));
  world.cloud.after.set(3, () => world.cloud.meddle("ref-queue", {}));
  const report = world.run(plan, world.approve(plan));
  assert.equal(report.reason, "dependency_changed");
  assert.equal(world.cloud.commands, 3);
  assert.equal(world.active("ref-a"), "old:100");
  assert.equal(world.active("ref-b"), "old:100");
  assert.equal(world.journal.holder(SCOPE), plan.planDigest);
});

test("failed D1 settings and incompatible queue changes keep dependent Workers from dispatching", () => {
  const first = new World();
  first.cloud.faults.set(1, "rejected");
  const failure = first.approved(request(first));
  assert.equal(failure.report.reason, "provider_rejected");
  assert.deepEqual(first.journal.read(failure.plan.planDigest).filter(({ to }) => to === "dispatched").map(({ change }) => change), [DB.ref]);
  assert.equal(first.cloud.effects.size, 0);
  assert.equal(first.journal.holder(SCOPE), null);
  assert.equal(first.run(failure.plan).head, failure.report.head);
  assert.equal(first.cloud.commands, 1);

  const second = new World();
  const renamed = second.plan([...second.releaseOf([100]), { ...QUEUE, desired: { ...QUEUE.desired, name: "queue-new" } }]);
  const blocked = validatePlan(renamed, second.cloud, second.policy, second.now, second.preflights());
  assert.ok(blocked.blockers.some(({ code, change }) => code === "still_in_use" && change === QUEUE.ref));
  assert.equal(second.run(renamed, second.approve(renamed)).reason, "validation_failed");
  assert.equal(second.cloud.commands, 0);
});

test("queue retention shortening needs an exact human approval even with a data recovery plan", () => {
  const world = new World();
  const plan = world.plan([{ ...QUEUE, desired: { ...QUEUE.desired, retentionSeconds: 60 } }], { dataRecoveryPlan: digest("backup evidence") });
  assert.equal(plan.approval.capability, "H");
  const service = world.approveOne(plan, QUEUE.ref, {}, "pipeline");
  assert.equal(world.run(plan, [service]).waiting, "approver_not_human");
  assert.equal(world.cloud.commands, 0);
  const human = world.approveOne(plan, QUEUE.ref);
  assert.equal(world.run(plan, [human]).state, "verified");
});

test("verified rollback selection checks origin and reverses the graph before asking for separate approval", () => {
  const world = new World();
  world.cloud.unhealthy.set("ref-b", { ok: false });
  const failed = world.approved(request(world));
  assert.equal(failed.report.reason, "readback_not_ok");
  const context = (knownGood: ReadonlySet<string>) => ({
    release: { verified: world.manifest, journals: world.journals, knownGood }, policy: world.policy,
    now: world.now, expiresAt: later(world.now, 600), dataRecoveryPlan: digest("reviewed data handling"),
  });
  const withoutOrigin = reviewRecovery(failed.plan, failed.report, world.cloud, context(new Set(["ref-version-a1"])));
  assert.equal(withoutOrigin.plan, null);
  assert.ok(withoutOrigin.validation?.blockers.some(({ code, change }) => code === "rollback_version_never_verified" && change === "ref-b"));
  const reviewed = reviewRecovery(failed.plan, failed.report, world.cloud, context(new Set(world.knownGood.keys())));
  const plan = reviewed.plan!;
  assert.ok(reviewed.validation?.valid);
  assert.deepEqual(plan.changes.map(({ ref }) => ref), ["ref-b", "ref-a", DB.ref, QUEUE.ref]);
  assert.equal(plan.approval.capability, "H");
  assert.equal(world.run(plan).waiting, "approval_missing");
  world.cloud.unhealthy.clear();
  const report = world.run(plan, world.approve(plan, { recovers: failed.plan.planDigest }));
  assert.equal(report.state, "verified");
  assert.equal(report.claims.dataRestored, false);
  assert.equal(world.active("ref-b"), "old:100");
  assert.equal(world.active("ref-a"), "old:100");
  assert.equal(world.journal.holder(SCOPE), null);
});

test("recovery will not overwrite a changed target or undo a prerequisite under an uncertain dependent", () => {
  const world = new World();
  world.cloud.faults.set(7, "late");
  const failed = world.approved(request(world));
  assert.equal(failed.report.unresolved.length, 1);
  const proposal = proposeRecovery(failed.plan, failed.report, world.cloud);
  assert.deepEqual(proposal.changes, []);
  assert.ok(proposal.manual.some(({ change, reason }) => change === DB.ref && reason === "dependent_recovery_unresolved"));

  const other = new World();
  other.cloud.unhealthy.set("ref-b", { ok: false });
  const broken = other.approved(request(other));
  other.cloud.meddle("ref-b", { state: { worker: "worker-b", active: [{ version: "ref-version-b1", percent: 60 }], lifecycleDigest: null } });
  const different = proposeRecovery(broken.plan, broken.report, other.cloud);
  assert.deepEqual(different.changes, []);
  assert.ok(different.manual.some(({ reason }) => reason === "recovery_state_changed_or_unverified"));
});


test("a reviewed rollback cannot dispatch after its target's version evidence changes", () => {
  const world = new World();
  world.cloud.unhealthy.set("ref-a", { ok: false });
  const failed = world.approved(world.releaseOf([100]));
  const result = reviewRecovery(failed.plan, failed.report, world.cloud, {
    release: { verified: world.manifest, journals: world.journals, knownGood: new Set(world.knownGood.keys()) }, policy: world.policy,
    now: world.now, expiresAt: later(world.now, 600), dataRecoveryPlan: digest("reviewed data handling"),
  });
  const rollback = result.plan!;
  assert.ok(result.validation?.valid);
  assert.equal(world.run(rollback).waiting, "approval_missing");
  const versions = world.cloud.versions.bind(world.cloud);
  world.cloud.versions = (ref) => versions(ref).map((version) => version.version === "ref-version-a1"
    ? { ...version, bundleDigest: digest("another bundle for this version") } : version);
  const sent = world.cloud.commands;
  const resultAfterChange = world.run(rollback, world.approve(rollback, { recovers: failed.plan.planDigest }));
  assert.equal(resultAfterChange.reason, "rollback_version_changed");
  assert.equal(world.cloud.commands, sent);
  assert.equal(world.active("ref-a"), "new:100");
  assert.equal(world.journal.holder(SCOPE), rollback.planDigest);
});


test("the connector sends the binding change first and refuses Worker upload when its proof is stale", async () => {
  for (const drift of [false, true]) {
    const s = stack();
    const parts = s.publish([...s.releaseOf([100]), ...s.setting("queue-a", { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 20 })]);
    assert.deepEqual(parts.map(({ ref }) => ref), [s.refs["queue-a"], s.refs["worker-a"], s.refs["worker-b"]]);
    const [queue, worker] = parts;
    const approvals = parts.map((part) => s.approve(part));
    await s.reserve(queue!);
    const deadline = { deadlineMs: 15_000 };
    assert.equal((await s.deploy(worker!, approvals[1]!, 1, deadline)).status, "error");
    assert.deepEqual(s.effects(), []);
    const applied = await s.apply(queue!, approvals[0]!, 1, deadline);
    assert.equal(why(applied), "ok", JSON.stringify(s.book.report(queue!.planDigest)));
    if (drift) {
      const target = s.collections.get("queues")!.find((item) => item.account === s.place.accountId)!;
      target.body = { ...target.body, settings: { message_retention_period: 604_800, delivery_delay: 30 } };
    }
    const result = await s.deploy(worker!, approvals[1]!, 2, deadline);
    assert.equal(why(result), drift ? "stale/source_changed" : "partial", JSON.stringify(s.book.report(worker!.planDigest)));
    assert.deepEqual(s.effects(), drift ? ["storage_change.patch.queues"] : ["storage_change.patch.queues", "release.post.versions", "release.post.deployments"]);
  }
});

test("a delayed healthy response cannot confirm changed serving state", () => {
  const world = new World();
  const plan = world.plan(world.releaseOf([100]));
  const all = world.approve(plan);
  world.cloud.health = () => { throw new NotAsked(); };
  const before = world.run(plan, all);
  assert.equal(before.waiting, "health_awaited");
  const ref = plan.changes[0]!.ref;
  const observed = world.cloud.observe(ref)!;
  world.cloud.meddle(ref, { state: { ...(observed.state as JsonObject), active: [{ version: "ref-version-a1", percent: 100 }] } });
  world.cloud.health = () => ({ ok: true, release: world.release });
  const result = world.run(plan, all);
  assert.equal(result.state, "failed");
  assert.equal(result.reason, "readback_differs");
  assert.equal(world.journal.holder(SCOPE), plan.planDigest);
  assert.equal(world.cloud.commands, 2);
});

test("resource provisioning and dependency-ordered deployment survive every recorded interruption without duplicate effects", async () => {
  const report = await rehearse(true);
  assert.equal(report.resourcesCreated, 4);
  assert.equal(report.cases, 2 * (report.persistenceBoundaries + report.executionBoundaries.length));
  assert.equal(report.duplicateIntents, 0);
  assert.equal(report.duplicateSends, 0);
  assert.ok(report.outcomes.persistence.verified > 0 && report.outcomes.execution.verified > 0);
  assert.ok(report.outcomes.persistence.held > 0 && report.outcomes.execution.held > 0);
});
