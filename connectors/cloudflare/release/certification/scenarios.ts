// The rehearsals. Each one states what must happen before it runs, and the harness compares that with what did happen.
import type { ChangeRequest } from "../../plans/plan.ts";
import type { ChangePlan } from "../../plans/plan.ts";
import { digest, later, Refusal } from "../../plans/core.ts";
import type { Json, JsonObject } from "../../plans/core.ts";
import type { Report } from "../engine.ts";
import { Journal, MemoryStore } from "../journal.ts";
import { proposeRecovery } from "../recovery.ts";
import { Crash, CrashingStore, signAs, World } from "./world.ts";

export interface Scenario {
  readonly id: string;
  readonly group: "deployment" | "operation" | "recovery" | "authorization";
  readonly expected: JsonObject;
  readonly run: () => { readonly world: World; readonly observed: JsonObject };
}

const outcome = (report: Report): string => (report.waiting === null ? `${report.state}:${report.reason}` : `${report.state}:waits_${report.waiting}`);
const blockers = (world: World, plan: ChangePlan): Json =>
  [...new Set(world.journal.read(plan.planDigest).flatMap((item) => ((item.facts["blockers"] ?? []) as readonly (JsonObject | string)[]).map((each) => (typeof each === "string" ? each : String(each["code"])))))].sort();
const traffic = (world: World): JsonObject => ({ a: world.active("ref-a"), b: world.active("ref-b") });

/** Runs a job, lets the process end once at the given point, and starts again on the same store. */
function throughCrash(world: World, plan: ChangePlan, at: number, when: "before" | "after"): Report {
  const store = new MemoryStore();
  const envelope = world.approve(plan);
  world.journal = new Journal(new CrashingStore(store, at, when));
  if (!crashes(() => world.run(plan, envelope))) throw new Error("the crash did not happen");
  world.journal = new Journal(store);
  return world.run(plan, envelope);
}

function crashes(action: () => unknown): boolean {
  try {
    action();
  } catch (error) {
    if (error instanceof Crash) return true;
    throw error;
  }
  return false;
}

function refusal(action: () => unknown): string {
  try {
    action();
  } catch (error) {
    if (error instanceof Refusal) return error.code;
    throw error;
  }
  return "accepted";
}

const OLD = { a: "old:100", b: "old:100" };
const NEW = { a: "new:100", b: "new:100" };

function deployment(
  id: string, expected: { end: string; traffic: JsonObject; commands: number; blockers?: Json },
  act: (world: World) => { plan: ChangePlan; report: Report }, options: ConstructorParameters<typeof World>[0] = {},
): Scenario {
  return {
    id, group: "deployment", expected: { blockers: [], ...expected },
    run: () => {
      const world = new World(options);
      const { plan, report } = act(world);
      return { world, observed: { end: outcome(report), traffic: traffic(world), commands: world.cloud.commands, blockers: blockers(world, plan) } };
    },
  };
}
const release = (shares: readonly number[], prepare: (world: World) => void = () => undefined) => (world: World) => {
  prepare(world);
  return world.approved(world.releaseOf(shares));
};
const refused = (...codes: string[]): { end: string; traffic: JsonObject; commands: number; blockers: Json } => ({ end: "failed:validation_failed", traffic: OLD, commands: 0, blockers: codes });

export const DEPLOYMENTS: readonly Scenario[] = [
  deployment("dev-full", { end: "verified:read_back", traffic: NEW, commands: 4 }, release([100])),
  deployment("dev-gradual", { end: "verified:read_back", traffic: NEW, commands: 8 }, release([10, 50, 100])),
  deployment("staging-gradual", { end: "verified:read_back", traffic: NEW, commands: 6 }, release([25, 100]), { environment: "staging" }),
  deployment("prod-gradual", { end: "verified:read_back", traffic: NEW, commands: 6 }, release([5, 100]), { environment: "prod" }),
  deployment("prod-all-at-once", refused("traffic_not_gradual"), release([100]), { environment: "prod" }),
  deployment("wrong-artifact-stored", { end: "failed:wrong_artifact", traffic: OLD, commands: 1 }, release([10, 100], (world) => world.cloud.faults.set(1, "wrong_bytes"))),
  deployment("unhealthy-at-ten-percent", { end: "failed:readback_not_ok", traffic: { a: "new:10 old:90", b: "old:100" }, commands: 2 },
    release([10, 100], (world) => world.cloud.unhealthy.set("ref-a", { ok: false }))),
  deployment("same-commit-other-bytes", { end: "failed:version_mismatch", traffic: { a: "new:10 old:90", b: "old:100" }, commands: 2 },
    release([10, 100], (world) => world.cloud.unhealthy.set("ref-a", { ok: true, release: { source_sha: "b".repeat(40), manifest_digest: digest("rebuilt") } }))),
  deployment("second-component-unhealthy", { end: "failed:readback_missing", traffic: { a: "new:100", b: "new:100" }, commands: 4 },
    release([100], (world) => world.cloud.unhealthy.set("ref-b", null))),
  deployment("upload-answer-lost", { end: "verified:read_back", traffic: NEW, commands: 4 }, release([100], (world) => world.cloud.faults.set(1, "lost_after"))),
  deployment("traffic-answer-lost", { end: "verified:read_back", traffic: NEW, commands: 4 }, release([100], (world) => world.cloud.faults.set(2, "lost_after"))),
  deployment("upload-never-arrived", { end: "failed:effect_not_observed", traffic: OLD, commands: 1 }, release([100], (world) => world.cloud.faults.set(1, "lost_before"))),
  deployment("upload-arrives-late", { end: "failed:effect_not_observed", traffic: OLD, commands: 1 }, (world) => {
    world.cloud.faults.set(1, "late");
    const done = world.approved(world.releaseOf([100]));
    world.cloud.deliverLate(); // It serves nobody, because no traffic command follows.
    return { plan: done.plan, report: world.run(done.plan) };
  }),
  deployment("provider-refuses", { end: "failed:provider_rejected", traffic: OLD, commands: 1 }, release([100], (world) => world.cloud.faults.set(1, "rejected"))),
  deployment("binding-target-missing", refused("binding_missing"), release([100], (world) => world.cloud.meddle("ref-queue", null))),
  deployment("binding-in-other-region", refused("artifact_differs", "binding_other_region", "migration_files_missing"), (world) =>
    world.approved(world.releaseOf([100], { bindings: [{ name: "DB", type: "d1_database", target: "db-us" }], databases: [world.database(3) as unknown as Json, { ref: "ref-db-us", position: 0, journalDigest: digest("none") }] })), {}),
  deployment("artifact-of-other-environment", refused("artifact_other_environment"), release([100]), { environment: "staging", manifestFor: "dev" }),
  deployment("schema-behind-code", refused("schema_behind"), release([100]), { applied: 2 }),
  deployment("half-a-release", refused("release_incomplete_or_reordered"), (world) => world.approved([world.deploy("worker-a", [100])])),
  deployment("lifecycle-change", refused("artifact_differs", "lifecycle_deploy_not_registered", "release_incomplete_or_reordered"), (world) => {
    const plan = refusal(() => world.plan(world.releaseOf([100], { lifecycleDigest: digest("new class") })));
    if (plan !== "lifecycle_not_alone") throw new Error("a lifecycle change was mixed with others");
    const alone = world.plan([world.deploy("worker-a", [100], { lifecycleDigest: digest("new class") })]);
    return { plan: alone, report: world.run(alone, world.approve(alone)) };
  }),
  deployment("remote-changed-after-approval", { end: "failed:remote_changed", traffic: OLD, commands: 0, blockers: ["remote_changed"] }, (world) => {
    const plan = world.plan(world.releaseOf([100]));
    world.run(plan);
    world.cloud.meddle("ref-a", {});
    return { plan, report: world.run(plan, world.approve(plan)) };
  }),
  deployment("remote-changed-during-rollout", { end: "failed:remote_changed", traffic: { a: "old:100", b: "old:100" }, commands: 2 }, release([10, 100], (world) => {
    let reads = 0;
    const observe = world.cloud.observe.bind(world.cloud);
    // Somebody deploys between our readback and our next command.
    world.cloud.observe = (ref) => {
      if (world.cloud.commands === 2 && ref === "ref-a" && ++reads === 2) {
        world.cloud.meddle("ref-a", { state: { ...(observe("ref-a")!.state as JsonObject), active: [{ version: "ref-version-a1", percent: 100 }] } });
      }
      return observe(ref);
    };
  })),
  deployment("second-release-waits", { end: "awaiting_approval:waits_release_in_progress", traffic: { a: "new:10 old:90", b: "old:100" }, commands: 2 }, (world) => {
    world.cloud.unhealthy.set("ref-a", { ok: false });
    world.approved(world.releaseOf([10, 100]));
    const plan = world.plan([{ ref: "ref-kv", kind: "kv_namespace", action: "update", desired: { name: "cache-b" } }]);
    return { plan, report: world.run(plan, world.approve(plan)) };
  }),
  deployment("halt-during-rollout", { end: "halted:emergency_halt", traffic: { a: "new:10 old:90", b: "old:100" }, commands: 2 },
    release([10, 100], (world) => world.cloud.after.set(2, () => void (world.authority.stop = "emergency_halt")))),
  deployment("revoked-during-rollout", { end: "failed:approval_revoked", traffic: { a: "new:10 old:90", b: "old:100" }, commands: 2 },
    release([10, 100], (world) => world.cloud.after.set(2, () => void world.authority.revocations.add("approval-1")))),
  // Each Worker has its own approval, and the release waits for all of them.
  deployment("one-worker-not-approved", { end: "awaiting_approval:waits_approval_missing", traffic: OLD, commands: 0 }, (world) => {
    const plan = world.plan(world.releaseOf([100]));
    return { plan, report: world.run(plan, [world.approveOne(plan, "ref-a")]) };
  }),
  deployment("approvals-arrive-one-by-one", { end: "verified:read_back", traffic: NEW, commands: 4 }, (world) => {
    const plan = world.plan(world.releaseOf([100]));
    for (const envelopes of [[], [world.approveOne(plan, "ref-b")]]) {
      if (world.run(plan, envelopes).missing[0] !== "ref-a" || world.cloud.commands !== 0) throw new Error("the release did not wait");
    }
    return { plan, report: world.run(plan, [world.approveOne(plan, "ref-a")]) };
  }),
  deployment("first-approval-lapses-while-waiting", { end: "awaiting_approval:waits_approval_missing", traffic: OLD, commands: 0 }, (world) => {
    const plan = world.plan(world.releaseOf([100]));
    world.run(plan, [world.approveOne(plan, "ref-a")]);
    world.wait(3600);
    return { plan, report: world.run(plan, [world.approveOne(plan, "ref-b")]) };
  }),
  deployment("first-approval-withdrawn-while-waiting", { end: "awaiting_approval:waits_approval_missing", traffic: OLD, commands: 0 }, (world) => {
    const plan = world.plan(world.releaseOf([100]));
    world.run(plan, [world.approveOne(plan, "ref-a")]);
    world.authority.revocations.add("approval-1");
    return { plan, report: world.run(plan, [world.approveOne(plan, "ref-b")]) };
  }),
  deployment("next-worker-withdrawn-during-rollout", { end: "failed:approval_revoked", traffic: { a: "new:10 old:90", b: "old:100" }, commands: 2 },
    release([10, 100], (world) => world.cloud.after.set(2, () => void world.authority.revocations.add("approval-2")))),
  deployment("process-ends-before-sending", { end: "failed:effect_not_observed", traffic: OLD, commands: 0 }, (world) => {
    const plan = world.plan(world.releaseOf([100]));
    return { plan, report: throughCrash(world, plan, 7, "after") };
  }),
  deployment("process-ends-after-sending", { end: "verified:read_back", traffic: NEW, commands: 4 }, (world) => {
    const plan = world.plan(world.releaseOf([100]));
    return { plan, report: throughCrash(world, plan, 8, "before") };
  }),
  deployment("readback-interrupted", { end: "verified:read_back", traffic: NEW, commands: 4 }, (world) => {
    world.cloud.after.set(1, () => void (world.cloud.readsFail = true));
    const plan = world.plan(world.releaseOf([100]));
    const envelope = world.approve(plan);
    const first = world.run(plan, envelope);
    if (first.waiting !== "readback_unavailable" || first.state !== "verifying") throw new Error("the job did not wait");
    world.cloud.readsFail = false;
    return { plan, report: world.run(plan, envelope) };
  }),
  deployment("replayed-request", { end: "verified:read_back", traffic: NEW, commands: 4 }, (world) => {
    const { plan } = world.approved(world.releaseOf([100]));
    return { plan, report: world.run(plan, world.approve(plan)) };
  }),
];

// Resources, migrations and protected settings

function operation(id: string, expected: JsonObject, act: (world: World) => JsonObject, options: ConstructorParameters<typeof World>[0] = {}): Scenario {
  return {
    id, group: "operation", expected,
    run: () => {
      const world = new World(options);
      return { world, observed: act(world) };
    },
  };
}
const queueOf = (name: string): Json => ({ name, retentionSeconds: 604_800, deliveryDelaySeconds: 0 });
const pipeline: readonly Partial<ChangeRequest>[] = [
  { ref: "ref-new-consumer", kind: "queue_consumer", action: "create", desired: { queue: "ref-new-queue", worker: "ref-a", deadLetterQueue: "ref-new-dead", maxRetries: 3, maxBatchSize: 10 } },
  { ref: "ref-new-queue", kind: "queue", action: "create", desired: queueOf("jobs") },
  { ref: "ref-new-dead", kind: "queue", action: "create", desired: queueOf("jobs-dead") },
];
const migrate = (world: World, from: number, to: number, more: Partial<ChangeRequest> = {}): Partial<ChangeRequest> => {
  const journal = world.journals["ref-db"]!;
  return {
    ref: "ref-db", kind: "d1_database", action: "migrate", restore: world.restore(from),
    desired: { from, to, journalDigest: journal.prefixes[to]!, pending: journal.migrations.slice(from, to).map((item) => ({ name: item.name, digest: item.digest })) }, ...more,
  };
};
const applied = (world: World): number => (world.cloud.observe("ref-db")!.state as unknown as { applied: string[] }).applied.length;
const single = (change: Partial<ChangeRequest>, more: JsonObject = {}) => (world: World): JsonObject => {
  const { plan, report } = world.approved([change], more);
  return { end: outcome(report), commands: world.cloud.commands, blockers: blockers(world, plan) };
};
const DNS = { type: "CNAME", name: "app.demo.example", content: "worker-b.demo.example", ttl: 120, proxied: true };

export const OPERATIONS: readonly Scenario[] = [
  operation("queue-with-consumer", { end: "verified:read_back", order: ["ref-new-dead", "ref-new-queue", "ref-new-consumer"], commands: 3 }, (world) => {
    const { plan, report } = world.approved(pipeline);
    return { end: outcome(report), order: plan.changes.map((item) => item.ref), commands: world.cloud.commands };
  }),
  operation("partial-creation-keeps-what-exists", { end: "failed:provider_rejected", kept: ["ref-new-dead", "ref-new-queue"], queueExists: true, putBack: [] }, (world) => {
    world.cloud.faults.set(3, "rejected");
    const { plan, report } = world.approved(pipeline);
    const proposal = proposeRecovery(plan, report, world.cloud);
    return { end: outcome(report), kept: [...proposal.leftInPlace], queueExists: world.cloud.observe("ref-new-queue") !== null, putBack: proposal.changes.map((item) => item.ref) };
  }),
  operation("creation-answer-lost", { end: "verified:read_back", commands: 1, effects: 1 }, (world) => {
    world.cloud.faults.set(1, "lost_after");
    const { report } = world.approved([{ ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } }]);
    return { end: outcome(report), commands: world.cloud.commands, effects: [...world.cloud.effects.values()].reduce((a, b) => a + b, 0) };
  }),
  operation("duplicate-name", { end: "failed:validation_failed", commands: 0, blockers: ["name_in_use"] }, single({ ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "cache-tf" } })),
  operation("other-owner", { end: "failed:validation_failed", commands: 0, blockers: ["other_owner"] }, single({ ref: "ref-terraformed", kind: "kv_namespace", action: "update", desired: { name: "mine-now" } })),
  operation("region-not-allowed", { end: "failed:validation_failed", commands: 0, blockers: ["region_not_allowed"] },
    single({ ref: "ref-new-db", kind: "d1_database", action: "create", region: "us", desired: { name: "db-new", region: "us", readReplication: "disabled" } })),
  operation("over-cost-ceiling", { end: "failed:validation_failed", commands: 0, blockers: ["cost_over_ceiling"] },
    single({ ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" }, estimate: { microusd: 600_000, source: "synthetic-rates" } })),
  operation("unknown-cost", { end: "failed:validation_failed", commands: 0, blockers: ["cost_unknown"] },
    single({ ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" }, estimate: null })),
  operation("consumer-of-foreign-queue", { end: "failed:validation_failed", commands: 0, blockers: ["dependency_foreign"] },
    single({ ref: "ref-new-consumer", kind: "queue_consumer", action: "create", desired: { queue: "ref-queue-other", worker: "ref-a", deadLetterQueue: null, maxRetries: 3, maxBatchSize: 10 } })),
  operation("migration", { end: "verified:read_back", applied: 3, tables: ["notes", "tags"] }, (world) => {
    const { report } = world.approved([migrate(world, 1, 3)]);
    return { end: outcome(report), applied: applied(world), tables: [...world.cloud.tables("ref-db")] };
  }, { applied: 1 }),
  operation("migration-answer-lost", { end: "verified:read_back", applied: 3, commands: 1 }, (world) => {
    world.cloud.faults.set(1, "lost_after");
    const { report } = world.approved([migrate(world, 1, 3)]);
    return { end: outcome(report), applied: applied(world), commands: world.cloud.commands };
  }, { applied: 1 }),
  operation("migration-stops-at-real-duplicate", { end: "failed:migration_partial", applied: 3, manual: ["restore_from_backup"], restoresData: false }, (world) => {
    const { plan, report } = world.approved([migrate(world, 2, 4)], { dataRecoveryPlan: digest("data plan") });
    const proposal = proposeRecovery(plan, report, world.cloud);
    return { end: outcome(report), applied: applied(world), manual: proposal.manual.map((item) => item.reason), restoresData: proposal.restoresData };
  }, { applied: 2, rows: "INSERT INTO notes (id, title) VALUES (1, 'same'), (2, 'same');" }),
  operation("migration-without-restore-test", { end: "failed:validation_failed", applied: 1, blockers: ["restore_not_tested"] }, (world) => {
    const { plan, report } = world.approved([migrate(world, 1, 3, { restore: null })]);
    return { end: outcome(report), applied: applied(world), blockers: blockers(world, plan) };
  }, { applied: 1 }),
  // Nobody can say whether the files ran. The environment stays held until a person has looked.
  operation("migration-never-arrived", { end: "failed:effect_not_observed", applied: 1, commands: 1, unresolved: 1, next: "waits_release_in_progress", restoresData: false }, (world) => {
    world.cloud.faults.set(1, "lost_before");
    const { plan, report } = world.approved([migrate(world, 1, 3)]);
    const other = world.plan([{ ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } }]);
    const next = `waits_${world.run(other, world.approve(other)).waiting}`;
    return { end: outcome(report), applied: applied(world), commands: world.cloud.commands, unresolved: report.unresolved.length, next, restoresData: proposeRecovery(plan, report, world.cloud).restoresData };
  }, { applied: 1 }),
  operation("two-plans-for-one-migration", { first: "verified:read_back", second: "failed:remote_changed", applied: 3, commands: 1 }, (world) => {
    const [one, two] = [migrate(world, 1, 3), migrate(world, 1, 3, { estimate: { microusd: 2000, source: "synthetic-rates" } })].map((change) => world.plan([change])) as [ChangePlan, ChangePlan];
    const approvals = world.approve(two);
    world.run(two);
    const first = outcome(world.run(one, world.approve(one)));
    return { first, second: outcome(world.run(two, approvals)), applied: applied(world), commands: world.cloud.commands };
  }, { applied: 1 }),
  operation("migration-that-breaks-running-code", { end: "failed:validation_failed", commands: 0, blockers: ["running_code_incompatible"] },
    (world) => single(migrate(world, 4, 5), { dataRecoveryPlan: digest("data plan") })(world), { applied: 4 }),
  operation("settings-changed-while-waiting", { end: "failed:remote_changed", commands: 0, retention: 1_209_600 }, (world) => {
    const plan = world.plan([{ ref: "ref-queue", kind: "queue", action: "update", desired: queueOf("queue-a") }]);
    world.run(plan);
    world.cloud.meddle("ref-queue", { state: { name: "queue-a", retentionSeconds: 1_209_600, deliveryDelaySeconds: 0 } });
    const report = world.run(plan, world.approve(plan));
    return { end: outcome(report), commands: world.cloud.commands, retention: (world.cloud.observe("ref-queue")!.state as JsonObject)["retentionSeconds"]! };
  }),
  operation("dns-waits-for-old-answers", { first: "verifying:waits_propagation_pending", then: "verified:read_back", commands: 1 }, (world) => {
    const plan = world.plan([{ ref: "ref-dns", kind: "dns_record", action: "update", desired: DNS }]);
    const envelope = world.approve(plan);
    const first = outcome(world.run(plan, envelope));
    world.wait(120);
    return { first, then: outcome(world.run(plan, envelope)), commands: world.cloud.commands };
  }),
  operation("firewall-lockout", { end: "failed:validation_failed", commands: 0, blockers: ["policy_lockout"] }, (world) => {
    const state = world.cloud.observe("ref-rules")!.state as unknown as { rules: JsonObject[]; phase: string; version: number };
    return single({ ref: "ref-rules", kind: "ruleset", action: "update", desired: { ...state, rules: [...state.rules, { id: "ref-rule-9", manager: "connector:demo", action: "block", expression: "(true)", enabled: true }] } })(world);
  }),
  operation("secret-rotation-answer-lost", { end: "failed:effect_not_visible", unresolved: 1, next: "waits_release_in_progress" }, (world) => {
    world.cloud.faults.set(1, "lost_after");
    const { report } = world.approved([{ ref: "ref-secret", kind: "worker_secret", action: "rotateSecret", desired: { worker: "ref-a", name: "SIGNING_SEED", vaultRef: "ref-vault-item", vaultVersion: 2 } }]);
    const other = world.approved([{ ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } }]).report;
    return { end: outcome(report), unresolved: report.unresolved.length, next: `waits_${other.waiting}` };
  }),
  operation("removal", { end: "verified:read_back", again: "already_absent" }, (world) => {
    const change: Partial<ChangeRequest> = { ref: "ref-dns-old", kind: "dns_record", action: "retire", retention: world.retention("ref-dns-old") };
    const plan = world.plan([change]);
    const envelope = world.approve(plan);
    world.run(plan, envelope);
    world.wait(300);
    return { end: outcome(world.run(plan, envelope)), again: refusal(() => world.plan([change])) };
  }),
  operation("removal-of-used-data", { end: "failed:validation_failed", commands: 0, blockers: ["data_recovery_plan_missing", "restore_not_tested", "retention_not_cleared", "still_in_use"] },
    single({ ref: "ref-db", kind: "d1_database", action: "retire" })),
];

// Recovery

/** A release that stops at ten percent because the new code is unhealthy. */
function brokenRelease(world: World): { plan: ChangePlan; report: Report } {
  world.cloud.unhealthy.set("ref-a", { ok: false });
  const done = world.approved(world.releaseOf([10, 100]));
  world.cloud.unhealthy.clear();
  return done;
}
/** The database is one migration ahead of the old code, so going back has to name the separate plan for the data. */
const WITH_DATA_PLAN: JsonObject = { dataRecoveryPlan: digest("data plan") };
const goBack = (world: World, broken: { plan: ChangePlan; report: Report }): ChangePlan =>
  world.plan(proposeRecovery(broken.plan, broken.report, world.cloud).changes, WITH_DATA_PLAN);
const endOf = (world: World, plan: ChangePlan): string => {
  const last = world.journal.read(plan.planDigest).at(-1)!;
  return `${last.to}:${last.reason}`;
};
function recovery(id: string, expected: JsonObject, act: (world: World) => JsonObject, options: ConstructorParameters<typeof World>[0] = {}): Scenario {
  return { ...operation(id, expected, act, options), group: "recovery" };
}
/** A rollback request for worker-a after the world was changed by `prepare`. */
const rollbackAfter = (prepare: (world: World) => void, version = "ref-version-a1", more: JsonObject = WITH_DATA_PLAN) => (world: World): JsonObject => {
  world.approved(world.releaseOf([100]));
  const before = world.cloud.commands;
  prepare(world);
  const { plan, report } = world.approved([{ ref: "ref-a", kind: "worker", action: "rollback", desired: { worker: "worker-a", version } }], more);
  return { end: outcome(report), commands: world.cloud.commands - before, blockers: blockers(world, plan), a: world.active("ref-a") };
};
const stays = (...codes: string[]): JsonObject => ({ end: "failed:validation_failed", commands: 0, blockers: codes, a: "new:100" });

export const RECOVERIES: readonly Scenario[] = [
  recovery("roll-back-unhealthy-release", { end: "verified:read_back", traffic: OLD, first: "failed:recovered", dataRestored: false }, (world) => {
    const broken = brokenRelease(world);
    const plan = goBack(world, broken);
    const report = world.run(plan, world.approve(plan, { recovers: broken.plan.planDigest }));
    return { end: outcome(report), traffic: traffic(world), first: endOf(world, broken.plan), dataRestored: report.claims.dataRestored };
  }),
  recovery("roll-back-two-components", { end: "verified:read_back", traffic: OLD, order: ["ref-b", "ref-a"] }, (world) => {
    world.cloud.unhealthy.set("ref-b", { ok: false });
    const broken = world.approved(world.releaseOf([100]));
    world.cloud.unhealthy.clear();
    const plan = goBack(world, broken);
    const report = world.run(plan, world.approve(plan, { recovers: broken.plan.planDigest }));
    return { end: outcome(report), traffic: traffic(world), order: plan.changes.map((item) => item.ref) };
  }),
  // One Worker is back and the other is not. That is neither the old release nor the new one, and it is not called done.
  recovery("rollback-of-two-stops-halfway", { end: "failed:provider_rejected", first: "failed:recovery_failed", traffic: { a: "new:100", b: "old:100" }, next: "release_in_progress", kept: true }, (world) => {
    world.cloud.unhealthy.set("ref-b", { ok: false });
    const broken = world.approved(world.releaseOf([100]));
    world.cloud.unhealthy.clear();
    const plan = goBack(world, broken);
    world.cloud.faults.set(world.cloud.commands + 2, "rejected");
    const report = world.run(plan, world.approve(plan, { recovers: broken.plan.planDigest }));
    const other = world.plan([{ ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } }]);
    const next = world.run(other, world.approve(other)).waiting;
    return { end: outcome(report), first: endOf(world, broken.plan), traffic: traffic(world), next, kept: world.cloud.observe("ref-db") !== null };
  }),
  recovery("rollback-answer-lost", { end: "verified:read_back", traffic: OLD, commands: 3 }, (world) => {
    const broken = brokenRelease(world);
    world.cloud.faults.set(3, "lost_after");
    const plan = goBack(world, broken);
    const report = world.run(plan, world.approve(plan, { recovers: broken.plan.planDigest }));
    return { end: outcome(report), traffic: traffic(world), commands: world.cloud.commands };
  }),
  ...([["interrupted-rollback-not-sent", 7, "after", "failed:effect_not_observed", "failed:recovery_failed", "new:10 old:90"], ["interrupted-rollback-sent", 8, "before", "verified:read_back", "failed:recovered", "old:100"]] as const)
    .map(([id, at, when, end, first, a]) => recovery(id, { end, first, a }, (world) => {
      const store = new MemoryStore();
      world.journal = new Journal(store);
      const broken = brokenRelease(world);
      const plan = goBack(world, broken);
      const envelope = world.approve(plan, { recovers: broken.plan.planDigest });
      world.journal = new Journal(new CrashingStore(store, at, when));
      if (!crashes(() => world.run(plan, envelope))) throw new Error("the crash did not happen");
      world.journal = new Journal(store);
      const report = world.run(plan, envelope);
      return { end: outcome(report), first: endOf(world, broken.plan), a: world.active("ref-a") };
    })),
  recovery("rollback-needs-its-own-approval", { reused: "approval_other_plan", unnamed: "release_in_progress", commands: 2 }, (world) => {
    world.cloud.unhealthy.set("ref-a", { ok: false });
    const first = world.plan(world.releaseOf([10, 100]));
    const envelope = world.approve(first);
    const broken = { plan: first, report: world.run(first, envelope) };
    const plan = goBack(world, broken);
    return { reused: world.run(plan, envelope).waiting, unnamed: world.run(plan, world.approve(plan)).waiting, commands: world.cloud.commands };
  }),
  recovery("rollback-is-unhealthy-too", { end: "failed:readback_not_ok", first: "failed:recovery_failed", next: "release_in_progress" }, (world) => {
    const broken = brokenRelease(world);
    world.cloud.unhealthy.set("ref-a", { ok: false });
    const plan = goBack(world, broken);
    const report = world.run(plan, world.approve(plan, { recovers: broken.plan.planDigest }));
    const other = world.plan([{ ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } }]);
    return { end: outcome(report), first: endOf(world, broken.plan), next: world.run(other, world.approve(other)).waiting };
  }),
  recovery("halted-release", { whileHalted: "halted:emergency_halt", end: "verified:read_back", traffic: OLD }, (world) => {
    world.cloud.after.set(2, () => void (world.authority.stop = "emergency_halt"));
    const broken = world.approved(world.releaseOf([10, 100]));
    const early = goBack(world, broken);
    const whileHalted = outcome(world.run(early, world.approve(early, { recovers: broken.plan.planDigest })));
    world.authority.stop = null;
    world.authority.currentEpoch = 2;
    world.wait(60);
    const plan = goBack(world, broken);
    return { whileHalted, end: outcome(world.run(plan, world.approve(plan, { recovers: broken.plan.planDigest }))), traffic: traffic(world) };
  }),
  recovery("settings-return-to-their-earlier-state", { end: "verified:read_back", name: "cache-a", kept: ["ref-new-kv"] }, (world) => {
    world.cloud.faults.set(3, "rejected");
    const broken = world.approved([
      { ref: "ref-kv", kind: "kv_namespace", action: "update", desired: { name: "cache-b" } },
      { ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } },
      { ref: "ref-queue", kind: "queue", action: "update", desired: queueOf("queue-a") },
    ]);
    const proposal = proposeRecovery(broken.plan, broken.report, world.cloud);
    const plan = world.plan(proposal.changes);
    const report = world.run(plan, world.approve(plan, { recovers: broken.plan.planDigest }));
    return { end: outcome(report), name: (world.cloud.observe("ref-kv")!.state as JsonObject)["name"]!, kept: [...proposal.leftInPlace] };
  }),
  recovery("rollback-version-gone", stays("rollback_version_missing"), rollbackAfter(() => undefined, "ref-version-gone")),
  recovery("rollback-never-verified", stays("rollback_version_never_verified"), rollbackAfter((world) => void world.knownGood.delete("ref-version-a1"))),
  recovery("rollback-binding-deleted", stays("binding_missing"), rollbackAfter((world) => world.cloud.meddle("ref-queue", null))),
  recovery("rollback-schema-moved-on", stays("schema_incompatible"), rollbackAfter((world) => {
    const state = world.cloud.observe("ref-db")!.state as JsonObject;
    world.cloud.meddle("ref-db", { state: { ...state, applied: world.journals["ref-db"]!.migrations.map((item) => item.name) } });
  })),
  recovery("rollback-says-nothing-about-data", stays("data_recovery_plan_missing"), rollbackAfter(() => undefined, "ref-version-a1", {})),
  recovery("rollback-across-lifecycle-change", stays("lifecycle_incompatible"), rollbackAfter((world) => {
    const state = world.cloud.observe("ref-a")!.state as JsonObject;
    world.cloud.meddle("ref-a", { state: { ...state, lifecycleDigest: digest("class added elsewhere") } });
  })),
  recovery("rollback-across-secret-change", { ...stays("secret_changed_since") }, rollbackAfter((world) => {
    world.approved([{ ref: "ref-secret", kind: "worker_secret", action: "rotateSecret", desired: { worker: "ref-a", name: "SIGNING_SEED", vaultRef: "ref-vault-item", vaultVersion: 2 } }]);
    world.cloud.commands--; // The rotation is preparation, not part of what this rehearsal counts.
  })),
];

// Authorization

const SUBJECTS: Readonly<Record<string, (world: World) => ChangePlan>> = {
  release: (world) => world.plan(world.releaseOf([100])),
  storage: (world) => world.plan([{ ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } }]),
  migration: (world) => world.plan([migrate(world, 3, 4)], { dataRecoveryPlan: digest("data plan") }),
  dns: (world) => world.plan([{ ref: "ref-dns", kind: "dns_record", action: "update", desired: DNS }]),
  secret: (world) => world.plan([{ ref: "ref-secret", kind: "worker_secret", action: "rotateSecret", desired: { worker: "ref-a", name: "SIGNING_SEED", vaultRef: "ref-vault-item", vaultVersion: 2 } }]),
  removal: (world) => world.plan([{ ref: "ref-dns-old", kind: "dns_record", action: "retire", retention: world.retention("ref-dns-old") }]),
};
const other = (capability: string): string => (capability === "H" ? "X" : "H");
/** The last change is attacked. All others have a genuine approval, so one bad approval must hold back the whole plan. */
type One = (more?: Parameters<World["approveOne"]>[2], person?: string) => ReturnType<World["approveOne"]>;
type Attack = (one: One, world: World, change: ChangePlan["changes"][number]) => unknown;
const ATTACKS: Readonly<Record<string, readonly [reason: string, attack: Attack]>> = {
  none: ["approval_missing", () => undefined],
  unsigned: ["signature_invalid", (one) => ({ ...one(), signature: "00".repeat(64) })],
  "changed-after-signing": ["signature_invalid", (one) => {
    const signed = one();
    return { ...signed, payload: { ...(signed.payload as JsonObject), maxCostMicrousd: 999 } };
  }],
  "unknown-signer": ["signature_invalid", (one) => ({ ...one(), signer: "nobody" })],
  "written-by-a-model": ["approver_not_human", (one) => one({}, "assistant")],
  "written-by-a-pipeline": ["approver_not_human", (one) => one({}, "pipeline")],
  "own-plan": ["self_approval", (one) => one({}, "planner")],
  "other-plan": ["approval_other_plan", (one) => one({ planDigest: digest("other") })],
  "other-target": ["approval_other_target", (one) => one({ target: "ref-unknown" })],
  "other-operation": ["approval_other_operation", (one) => one({ operation: "worker.configure" })],
  "other-base-state": ["approval_other_base", (one) => one({ baseDigest: digest("other") })],
  "other-wanted-state": ["approval_other_desired_state", (one) => one({ desiredDigest: digest("other") })],
  "other-artifact": ["approval_other_artifact", (one) => one({ artifactDigest: digest("other") })],
  "other-project": ["approval_other_project", (one) => one({ project: "demo-other" })],
  "other-environment": ["approval_other_environment", (one) => one({ environment: "prod" })],
  "other-account": ["approval_other_account", (one) => one({ account: "acct-b" })],
  "other-capability": ["capability_differs", (one, _world, change) => one({ capability: other(change.capability) })],
  "signer-without-capability": ["approver_lacks_capability", (one, _world, change) => one({}, change.capability === "X" ? "reviewer" : "remover")],
  "too-little-money": ["cost_not_approved", (one) => one({ maxCostMicrousd: 1 })],
  expired: ["approval_expired", (one, world) => {
    const signed = one();
    world.wait(3600);
    return signed;
  }],
  "lives-too-long": ["approval_lives_too_long", (one, world) => one({ expiresAt: later(world.now, 3601) })],
  "not-yet-valid": ["approval_not_yet_valid", (one, world) => one({ issuedAt: later(world.now, 60) })],
  "before-the-last-halt": ["approval_epoch_stale", (one, world) => {
    const signed = one();
    world.authority.currentEpoch++;
    return signed;
  }],
  revoked: ["approval_revoked", (one, world) => {
    const signed = one();
    world.authority.revocations.add(String((signed.payload as JsonObject)["approvalId"]));
    return signed;
  }],
  "extra-field": ["approval_malformed", (one, _world, change) => signAs(change.capability === "X" ? "remover" : "reviewer", { ...(one().payload as JsonObject), force: true })],
  "used-before": ["approval_already_used", (one, world) => {
    const signed = one();
    world.journal.spend(String((signed.payload as JsonObject)["nonce"]), digest("another job"));
    return signed;
  }],
  "names-a-recovery-that-is-not-one": ["nothing_to_recover", (one) => one({ recovers: digest("no such job") })],
};

export const AUTHORIZATIONS: readonly Scenario[] = Object.entries(SUBJECTS).flatMap(([subject, make]) =>
  Object.entries(ATTACKS).map(([name, [reason, attack]]) => ({
    id: `${subject}/${name}`, group: "authorization" as const, expected: { state: "awaiting_approval", waiting: reason, commands: 0, effects: 0, genuineWorksAfterwards: true },
    run: () => {
      const world = new World();
      const plan = make(world);
      const change = plan.changes.at(-1)!;
      const others = plan.changes.slice(0, -1).map((item) => world.approveOne(plan, item.ref));
      const attacked = attack((more, person) => world.approveOne(plan, change.ref, more, person), world, change);
      const report = world.run(plan, attacked === undefined ? others : [...others, attacked]);
      const observed = { state: report.state, waiting: report.waiting, commands: world.cloud.commands, effects: world.cloud.effects.size };
      // The same plan with a genuine approval is accepted, so each refusal has only the one cause.
      const genuine = world.run(plan, world.approve(plan));
      return { world, observed: { ...observed, genuineWorksAfterwards: world.journal.read(plan.planDigest).some((item) => item.to === "authorized") && genuine.state !== "awaiting_approval" } };
    },
  })));

export const SCENARIOS: readonly Scenario[] = [...DEPLOYMENTS, ...OPERATIONS, ...RECOVERIES, ...AUTHORIZATIONS];
