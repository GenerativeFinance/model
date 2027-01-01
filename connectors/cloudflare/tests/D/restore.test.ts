// The gate after a restore, alone: without Session B's ledger, which often refuses the same cases first. integration: mock
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { mock, test } from "node:test";
import { History, MemoryStore as Snapshots } from "../../inventory/history.ts";
import { resourceEvidence } from "../../inventory/serving.ts";
import type { ResourceEvidence } from "../../inventory/serving.ts";
import { canonical, digest, later } from "../../plans/core.ts";
import type { JsonObject } from "../../plans/core.ts";
import { stateDigest } from "../../plans/plan.ts";
import type { ChangePlan } from "../../plans/plan.ts";
import { signAs, SQL, START, World } from "../../release/certification/world.ts";
import { haltJob, runJob } from "../../release/engine.ts";
import type { Report } from "../../release/engine.ts";
import { VERSION_EVIDENCE, usablePreflight } from "../../release/evidence.ts";
import type { Joined, VersionEvidence } from "../../release/evidence.ts";
import { FileStore, Journal, MemoryStore } from "../../release/journal.ts";
import type { Store } from "../../release/journal.ts";
import { positionOf, reconcile, RESOLUTION, RestoreGate, sightOf } from "../../release/restore.ts";
import type { Sight, Situation } from "../../release/restore.ts";
import { demoCloud, EPOCH, fail, find, fixedClock, scan } from "../C/cloud.ts";
import { refuses } from "./helpers.ts";
import { Disk } from "./restore-cases.ts";

const PLACE = { project: "demo-gefi", environment: "dev", account: "acct-a" };

/** The engine, its store, and a witness. Nothing else stands in the way of a command. */
class Lone {
  readonly disk = new Disk();
  readonly world = new World({ store: this.disk });
  readonly gate: RestoreGate;
  readonly evidence = new Map<string, VersionEvidence>();
  approvals: string | null = digest("ledger");
  constructor(witness: Store = new MemoryStore()) {
    this.gate = new RestoreGate(witness, PLACE);
  }
  run(plan: ChangePlan, envelopes: readonly unknown[]): Report {
    return runJob(plan, envelopes, { ...this.world.ports(), fence: this.gate });
  }
  sight(ref: string): Sight {
    const seen = this.world.cloud.observe(ref)!;
    const worker = seen.kind === "worker";
    const active = ((seen.state as JsonObject)["active"] ?? []) as unknown as readonly { version: string }[];
    return {
      ref, kind: seen.kind, usable: true, observedAt: this.world.now, snapshot: digest("scan"), state: stateDigest(seen), active: active.map((item) => item.version),
      versions: worker ? this.world.cloud.versions(ref).map((item) => item.version) : [],
      ...(seen.kind === "d1_database" ? { migration: positionOf(seen.state, this.world.journals[ref]) } : {}),
    };
  }
  now(edit: (sights: Sight[]) => Sight[] = (sights) => sights): Situation {
    return {
      ...PLACE, journal: this.world.journal, sights: edit(["ref-a", "ref-b", "ref-db", "ref-kv", "ref-queue"].map((ref) => this.sight(ref))), evidence: (version) => this.evidence.get(version) ?? null,
      trusted: new Set(this.world.knownGood.keys()), journals: this.world.journals, authority: this.world.authority, approvals: this.approvals,
    };
  }
  note(): void {
    this.gate.note(this.now(), this.world.now);
  }
  codes(edit?: (sights: Sight[]) => Sight[]): string[] {
    return [...new Set(reconcile(this.now(edit), this.gate.noted(), this.gate.generation()).findings.map((item) => item.code))].sort();
  }
  putBack(copy: ReadonlyMap<string, string>): number {
    this.disk.putBack(copy);
    this.world.journal = new Journal(this.disk);
    this.world.authority.currentEpoch++;
    this.world.wait(60);
    return this.gate.begin("restorer", this.world.now);
  }
  opens(generation: number): string | null {
    return this.gate.open(generation, () => this.now(), this.world.authority, () => this.world.now).reason;
  }
}
const KV = [{ ref: "ref-kv", kind: "kv_namespace", action: "update", desired: { name: "cache-b" } }] as const;

test("without the gate an old store sends an upload twice, and with it never", () => {
  for (const guarded of [false, true]) {
    const lone = new Lone();
    const { world } = lone;
    const plan = world.plan(world.releaseOf([100]));
    const approvals = world.approve(plan);
    const run = (): Report => (guarded ? lone.run(plan, approvals) : runJob(plan, approvals, world.ports()));
    // Copied at the moment at which the job was allowed to begin.
    lone.note();
    let copy = lone.disk.copy();
    world.cloud.after.set(1, () => { world.authority.stop = "emergency_halt"; });
    const put = lone.disk.putOnce.bind(lone.disk);
    lone.disk.putOnce = (key, value) => {
      if (value.includes('"to":"dispatched"') && world.cloud.commands === 0) copy = lone.disk.copy();
      return put(key, value);
    };
    run();
    assert.equal(world.cloud.commands, 1);
    world.authority.stop = null;
    world.cloud.after.clear();
    lone.disk.putBack(copy);
    world.journal = new Journal(lone.disk);
    if (guarded) lone.gate.begin("restorer", world.now);
    if (guarded) refuses("restore_not_reconciled", run);
    else run();
    const uploads = world.cloud.versions("ref-a").length - 1;
    assert.equal(uploads, guarded ? 1 : 2);
    assert.equal(Math.max(...world.cloud.effects.values()), guarded ? 1 : 2, "effects of one intent");
  }
});

test("while it is closed nothing is written, and a job at work stops before its next command", () => {
  const lone = new Lone();
  const { world } = lone;
  const plan = world.plan(KV);
  lone.gate.begin("restorer", world.now);
  const before = lone.disk.copy();
  refuses("restore_not_reconciled", () => lone.run(plan, world.approve(plan)));
  refuses("restore_not_reconciled", () => haltJob(plan, { ...world.ports(), fence: lone.gate }, "stopped_by_person"));
  refuses("restore_not_reconciled", () => lone.note());
  assert.deepEqual(lone.disk.copy(), before);

  const other = new Lone();
  const release = other.world.plan(other.world.releaseOf([100]));
  other.world.cloud.after.set(1, () => void other.gate.begin("restorer", other.world.now));
  const report = other.run(release, other.world.approve(release));
  assert.deepEqual([other.world.cloud.commands, report.waiting, report.state], [1, "restore_not_reconciled", "verifying"]);
});

test("a plan of before the restore is over, also with a fresh approval, and a later one works", () => {
  const lone = new Lone();
  const { world } = lone;
  lone.note();
  const plan = world.plan(KV);
  const generation = lone.putBack(lone.disk.copy());
  assert.equal(lone.gate.outdated(plan), "restore_not_reconciled");
  assert.equal(lone.opens(generation), null);
  const report = lone.run(plan, world.approve(plan));
  assert.deepEqual([report.state, report.reason, world.cloud.commands], ["failed", "plan_from_before_restore", 0]);
  assert.equal(world.journal.read(plan.planDigest).some((item) => item.to === "authorized"), false, "it takes neither the environment nor the budget");
  world.wait(1);
  const next = world.plan([{ ...KV[0], desired: { name: "cache-c" } }]);
  assert.equal(lone.run(next, world.approve(next)).state, "verified");
});

test("a job that is allowed to begin is checked again right before its command", () => {
  const lone = new Lone();
  const { world } = lone;
  const plan = world.plan(KV);
  lone.note();
  // Authorized, then the store is copied, put back and opened.
  runJob(plan, world.approve(plan), { ...world.ports(), fence: lone.gate }, () => "next_call");
  assert.equal(world.journal.read(plan.planDigest).at(-1)!.to, "authorized");
  const generation = lone.putBack(lone.disk.copy());
  assert.equal(lone.opens(generation), null);
  const report = lone.run(plan, []);
  assert.deepEqual([report.state, report.reason, world.cloud.commands], ["failed", "plan_from_before_restore", 0]);
});

test("each thing that does not fit has a name of its own", () => {
  const settled = (): Lone => {
    const lone = new Lone();
    const plan = lone.world.plan(KV);
    assert.equal(lone.run(plan, lone.world.approve(plan)).state, "verified");
    lone.world.wait(5);
    lone.note();
    lone.putBack(lone.disk.copy());
    assert.deepEqual(lone.codes(), []);
    return lone;
  };
  const only = (ref: string, change: Partial<Sight>) => (sights: Sight[]): Sight[] => sights.map((item) => (item.ref === ref ? { ...item, ...change } : item));
  const files = new World().journals["ref-db"]!;
  const cases: readonly (readonly [string, (lone: Lone) => string[], readonly string[]])[] = [
    ["a setting changed behind our back", (l) => { l.world.cloud.meddle("ref-kv", { state: { name: "else" } }); return l.codes(); }, ["state_unexplained"]],
    ["a resource is gone", (l) => l.codes(only("ref-queue", { state: null })), ["state_unexplained"]],
    ["a resource is not in the scan", (l) => l.codes((all) => all.filter((item) => item.ref !== "ref-queue")), ["inventory_incomplete"]],
    ["the scan is older than the record", (l) => l.codes(only("ref-queue", { observedAt: START })), ["inventory_older_than_checkpoint"]],
    ["the scan has no time", (l) => l.codes(only("ref-queue", { observedAt: null })), ["inventory_older_than_checkpoint"]],
    ["the scan is older than the last command", (l) => l.codes(only("ref-kv", { observedAt: "2025-12-31T00:00:00Z" })), ["inventory_older_than_checkpoint", "inventory_older_than_journal"]],
    ["a version that nobody can explain", (l) => l.codes(only("ref-a", { versions: ["ref-version-x", "ref-version-a1"] })), ["origin_missing"]],
    ["nobody read the migrations", (l) => l.codes(only("ref-db", { migration: null })), ["migration_history_unread"]],
    ["the database is of an earlier day", (l) => l.codes(only("ref-db", { migration: { position: 2, digest: files.prefixes[2]! } })), ["migration_behind"]],
    ["the reviewed files are others", (l) => {
      const { journals } = l.world;
      const other = { ...journals["ref-db"]!, prefixes: journals["ref-db"]!.prefixes.map((_, index) => digest(["other", index])) };
      return [...new Set(reconcile({ ...l.now(), journals: { "ref-db": other } }, l.gate.noted(), 1).findings.map((item) => item.code))];
    }, ["migration_incompatible"]],
    ["the serving code needs a later file", (l) => {
      l.evidence.set("ref-version-a1", { contract: VERSION_EVIDENCE, databases: [{ ref: "ref-db", position: 4, journalDigest: files.prefixes[4]! }] } as unknown as VersionEvidence);
      return l.codes();
    }, ["migration_incompatible"]],
    ["the serving code needs a database that was not read", (l) => {
      l.evidence.set("ref-version-a1", { contract: VERSION_EVIDENCE, databases: [{ ref: "ref-db", position: 3, journalDigest: files.prefixes[3]! }] } as unknown as VersionEvidence);
      return l.codes(only("ref-db", { migration: undefined } as unknown as Partial<Sight>));
    }, ["migration_history_unread"]],
    ["nobody noted the ledger", (l) => { l.approvals = null; return l.codes(); }, ["approval_checkpoint_missing"]],
    ["the ledger is of an earlier day", (l) => { l.world.authority.currentEpoch = 0; return l.codes(); }, ["approval_ledger_behind"]],
    ["the epoch did not move", (l) => { l.world.authority.currentEpoch = 1; return l.codes(); }, ["epoch_not_advanced"]],
    ["a receipt was changed", (l) => {
      const copy = new Map(l.disk.copy());
      const name = [...copy.keys()].find((item) => item.endsWith("/000003"))!;
      copy.set(name, copy.get(name)!.replace("needs_D", "needs_X"));
      l.disk.putBack(copy);
      return l.codes();
    }, ["journal_damaged"]],
  ];
  for (const [name, act, expected] of cases) assert.deepEqual(act(settled()), expected, name);
});

test("a store of another history, and an upload that the provider no longer lists, are found", () => {
  const [lone, twin] = [new Lone(), new Lone()];
  for (const each of [lone, twin]) {
    const plan = each.world.plan(KV);
    if (each === twin) each.world.wait(1); // The same job, a second later. Its receipts are others, and there are as many.
    each.run(plan, each.world.approve(plan));
    each.world.wait(5);
  }
  lone.note();
  lone.putBack(twin.disk.copy());
  assert.deepEqual(lone.codes(), ["journal_diverged"]);

  const other = new Lone();
  const release = other.world.plan(other.world.releaseOf([100]));
  assert.equal(other.run(release, other.world.approve(release)).state, "verified");
  for (const version of ["ref-a", "ref-b"].flatMap((ref) => other.world.cloud.versions(ref))) other.world.knownGood.set(version.version, other.world.release);
  other.world.wait(5);
  other.note();
  other.putBack(other.disk.copy());
  assert.deepEqual(other.codes(), []);
  assert.deepEqual(other.codes((all) => all.map((item) => (item.ref === "ref-a" ? { ...item, versions: ["ref-version-a1"] } : item))), ["version_missing"]);
});

test("only a person with the right, for exactly this situation, opens what is held", () => {
  const lone = new Lone();
  const { world, gate } = lone;
  const plan = world.plan(KV);
  const copy = lone.disk.copy();
  lone.run(plan, world.approve(plan));
  world.wait(5);
  lone.note();
  const generation = lone.putBack(copy);
  const attempt = (decision: unknown, authority = world.authority, look = (): Situation => lone.now()) => gate.open(generation, look, authority, () => world.now, decision);
  const about = attempt(null).reconciliation!;
  assert.deepEqual([about.outcome, about.findings.map((item) => item.code)], ["held", ["backup_stale"]]);
  const body = {
    contract: RESOLUTION, reconciliation: about.digest, ...PLACE, generation, epoch: world.authority.currentEpoch, findings: ["backup_stale"], issuedAt: world.now, expiresAt: later(world.now, 600),
  };
  const cases: readonly (readonly [string, unknown])[] = [
    ["signature_invalid", "yes"],
    ["signature_invalid", { ...signAs("reviewer", body), signer: "planner" }],
    ["approver_not_human", signAs("assistant", body)],
    ["approver_not_human", signAs("pipeline", body)],
    ["approver_lacks_capability", signAs("remover", body)],
    ["decision_malformed", signAs("reviewer", { ...body, force: true })],
    ["decision_about_something_else", signAs("reviewer", { ...body, reconciliation: digest("other") })],
    ["decision_about_something_else", signAs("reviewer", { ...body, account: "acct-b" })],
    ["decision_about_something_else", signAs("reviewer", { ...body, generation: 2 })],
    ["decision_about_something_else", signAs("reviewer", { ...body, findings: ["unknown_send"] })],
    ["approval_epoch_stale", signAs("reviewer", { ...body, epoch: 1 })],
    ["approval_lives_too_long", signAs("reviewer", { ...body, expiresAt: later(world.now, 3601) })],
    ["approval_lives_too_long", signAs("reviewer", { ...body, expiresAt: world.now })],
    ["approval_not_yet_valid", signAs("reviewer", { ...body, issuedAt: later(world.now, 1) })],
    ["approval_expired", signAs("reviewer", { ...body, issuedAt: later(world.now, -600), expiresAt: world.now })],
  ];
  for (const [reason, decision] of cases) assert.equal(attempt(decision).reason, reason);
  const good = signAs("reviewer", body);
  world.authority.stop = "emergency_halt";
  assert.equal(attempt(good).reason, "emergency_halt");
  world.authority.stop = null;
  assert.equal(attempt(good, world.authority, () => ({ ...lone.now(), account: "acct-b" })).reason, "restore_other_environment");
  assert.equal(gate.open(2, () => lone.now(), world.authority, () => world.now, good).reason, "restore_superseded");
  assert.equal(gate.open(0, () => lone.now(), world.authority, () => world.now, good).reason, "restore_superseded");
  assert.equal(gate.closed(), "restore_not_reconciled");
  assert.deepEqual([attempt(good).state, gate.closed()], ["open", null]);
  // Again, without a decision and in a world that has moved on: it stays as it was opened.
  world.cloud.meddle("ref-kv", { state: { name: "else" } });
  assert.equal(attempt(null).reconciliation!.digest, about.digest);
});

test("mixed inventory revisions cannot open a restored environment with a release holder", () => {
  const lone = new Lone();
  const { world, gate } = lone;
  const plan = world.plan(KV);
  runJob(plan, world.approve(plan), { ...world.ports(), fence: gate }, () => "next_call");
  const owner = world.journal.ownerLine("demo-gefi dev acct-a");
  assert.equal(world.journal.holder("demo-gefi dev acct-a"), plan.planDigest);
  lone.note();
  const generation = lone.putBack(lone.disk.copy());
  const restored = lone.disk.copy();
  const result = gate.open(generation, () => lone.now((sights) => sights.map((sight) => (
    sight.kind === "d1_database" ? { ...sight, snapshot: digest("another inventory revision") } : sight
  ))), world.authority, () => world.now);

  assert.equal(result.reason, "evidence_insufficient");
  assert.deepEqual(result.reconciliation?.findings, [{ code: "inventory_revision_mixed", about: null }]);
  assert.equal(gate.closed(), "restore_not_reconciled");
  refuses("restore_not_reconciled", () => lone.run(plan, []));
  assert.deepEqual(lone.disk.copy(), restored);
  assert.deepEqual(world.journal.ownerLine("demo-gefi dev acct-a"), owner);
  assert.equal(world.cloud.commands, 0);

  const first = gate.open(generation, () => lone.now(), world.authority, () => world.now);
  const second = gate.open(generation, () => assert.fail("an opened generation needs no second scan"), world.authority, () => world.now);
  assert.equal(first.state, "open");
  assert.deepEqual(second, first);
  assert.deepEqual(world.journal.ownerLine("demo-gefi dev acct-a"), owner);
  assert.equal(world.cloud.commands, 0);
});

test("a reconciled environment still checks the current schema before a rollback", () => {
  for (const applied of [3, 5]) {
    const lone = new Lone();
    const { world, gate } = lone;
    const target = world.cloud.versions("ref-a")[0]!.version;
    const release = world.plan(world.releaseOf([100]));
    assert.equal(lone.run(release, world.approve(release)).state, "verified");
    const database = world.cloud.observe("ref-db")!;
    world.cloud.meddle("ref-db", { state: { ...database.state as JsonObject, applied: SQL.slice(0, applied).map(({ path }) => path) } });
    world.wait(1);
    lone.note();
    const generation = lone.putBack(lone.disk.copy());
    assert.equal(lone.opens(generation), null);
    world.wait(1);

    const plan = world.plan([{ ref: "ref-a", kind: "worker", action: "rollback", desired: { worker: "worker-a", version: target } }],
      { dataRecoveryPlan: digest("reviewed synthetic recovery") });
    const commands = world.cloud.commands;
    const report = lone.run(plan, world.approve(plan));
    if (applied === 3) {
      assert.equal(report.state, "verified");
      assert.equal(world.cloud.commands, commands + 1);
    } else {
      assert.equal(report.state, "failed");
      assert.ok((world.journal.read(report.job).at(-1)?.facts["blockers"] as readonly { code: string }[] | undefined)?.some((item) => item.code === "schema_incompatible"));
      assert.equal(world.cloud.commands, commands);
    }
    assert.equal(gate.closed(), null);
    assert.equal(world.journal.read(release.planDigest).at(-1)?.to, "verified");
  }
});

test("a held decision binds the current approval checkpoint and inventory revision", () => {
  const lone = new Lone();
  const { world, gate } = lone;
  const generation = lone.putBack(lone.disk.copy());
  const open = (decision: unknown, revision: string) => gate.open(generation, () => lone.now((sights) =>
    sights.map((sight) => ({ ...sight, snapshot: digest(revision) }))), world.authority, () => world.now, decision);
  const old = open(null, "old").reconciliation!;
  const decision = signAs("reviewer", {
    contract: RESOLUTION, reconciliation: old.digest, ...PLACE, generation, epoch: old.epoch,
    findings: ["checkpoint_missing"], issuedAt: world.now, expiresAt: later(world.now, 600),
  });
  assert.equal(open(decision, "new").reason, "decision_about_something_else");
  lone.approvals = digest("new ledger checkpoint");
  assert.equal(open(decision, "old").reason, "decision_about_something_else");
  assert.deepEqual([gate.closed(), world.cloud.commands], ["restore_not_reconciled", 0]);
});

test("an authority change during reconciliation keeps the generation closed", () => {
  for (const change of ["halt", "epoch"]) {
    const lone = new Lone();
    const { world, gate } = lone;
    lone.note();
    const generation = lone.putBack(lone.disk.copy());
    const result = gate.open(generation, () => lone.now(), world.authority, () => {
      if (change === "halt") world.authority.stop = "emergency_halt";
      else world.authority.currentEpoch++;
      return world.now;
    });
    assert.deepEqual([result.state, gate.closed(), world.cloud.commands], ["closed", "restore_not_reconciled", 0]);
  }
});

test("watch detects a missing owner line even when the journal still has every receipt", () => {
  const lone = new Lone();
  const { world, gate } = lone;
  const plan = world.plan(KV);
  assert.equal(lone.run(plan, world.approve(plan)).state, "verified");
  lone.note();
  const copy = new Map(lone.disk.copy());
  const claims = [...copy.keys()].filter((name) => name.startsWith("claims/")).sort();
  assert.equal(claims.length, 2);
  copy.delete(claims[1]!);
  lone.disk.putBack(copy);
  assert.equal(gate.watch(world.journal, world.now), true);
  assert.equal(gate.closed(), "restore_not_reconciled");
});

test("the person who put the store back does not decide about it, and the last one to begin wins", () => {
  const lone = new Lone();
  const { world, gate } = lone;
  world.authority.currentEpoch = 2; // Nothing was ever noted.
  const decision = (generation: number, about: string): unknown => signAs("reviewer", {
    contract: RESOLUTION, reconciliation: about, ...PLACE, generation, epoch: 2, findings: ["checkpoint_missing"], issuedAt: world.now, expiresAt: later(world.now, 600),
  });
  const look = (): Situation => lone.now();
  const about = (generation: number): string => gate.open(generation, look, world.authority, () => world.now).reconciliation!.digest;
  const own = gate.begin("reviewer", world.now);
  assert.equal(gate.open(own, look, world.authority, () => world.now, decision(own, about(own))).reason, "self_approval");
  const next = gate.begin("restorer", world.now);
  const right = decision(next, about(next));
  let begun = false;
  const raced = gate.open(next, () => {
    if (!begun) gate.begin("restorer-two", world.now);
    begun = true;
    return lone.now();
  }, world.authority, () => world.now, right);
  assert.deepEqual([raced.state, raced.reason, gate.closed()], ["closed", "restore_superseded", "restore_not_reconciled"]);
});

test("no decision stands in for evidence that is missing, and a withdrawn approval is named", () => {
  const lone = new Lone();
  const { world, gate } = lone;
  const plan = world.plan(KV);
  runJob(plan, world.approve(plan), { ...world.ports(), fence: gate }, () => "next_call"); // It has its approval and has sent nothing.
  lone.note();
  const generation = lone.putBack(lone.disk.copy());
  assert.deepEqual(lone.codes(), []);
  world.authority.revocations.add("approval-1");
  assert.deepEqual(lone.codes(), ["grant_changed"]);
  const blind = (): Situation => lone.now((all) => all.map((item) => (item.ref === "ref-a" ? { ...item, usable: false } : item)));
  const first = gate.open(generation, blind, world.authority, () => world.now);
  assert.deepEqual([first.reason, first.reconciliation!.outcome], ["evidence_insufficient", "denied"]);
  const decision = signAs("reviewer", {
    contract: RESOLUTION, reconciliation: first.reconciliation!.digest, ...PLACE, generation, epoch: world.authority.currentEpoch,
    findings: ["grant_changed", "inventory_incomplete"], issuedAt: world.now, expiresAt: later(world.now, 600),
  });
  assert.equal(gate.open(generation, blind, world.authority, () => world.now, decision).reason, "evidence_insufficient");
  assert.equal(gate.closed(), "restore_not_reconciled");
});

test("a process finds out by itself that its store was put back", () => {
  const lone = new Lone();
  const { world, gate } = lone;
  assert.equal(gate.watch(world.journal, world.now), false, "nothing was ever noted");
  const copy = lone.disk.copy();
  const plan = world.plan(KV);
  lone.run(plan, world.approve(plan));
  lone.note();
  assert.equal(gate.watch(world.journal, world.now), false);
  lone.disk.putBack(copy);
  assert.equal(gate.watch(world.journal, world.now), true);
  assert.deepEqual([gate.closed(), gate.generation()], ["restore_not_reconciled", 1]);
  assert.equal(gate.watch(world.journal, world.now), true);
  assert.equal(gate.generation(), 1, "it is said once");
});

test("a job that ended between its receipt and its answer is not known to have sent nothing", () => {
  const lone = new Lone();
  const { world } = lone;
  const plan = world.plan(KV);
  let copy = lone.disk.copy();
  world.cloud.after.set(1, () => { copy = lone.disk.copy(); });
  lone.run(plan, world.approve(plan));
  world.wait(5);
  // The copy ends at `dispatched`, and the witness has heard nothing newer than that.
  lone.disk.putBack(copy);
  world.journal = new Journal(lone.disk);
  assert.equal(world.journal.read(plan.planDigest).at(-1)!.to, "dispatched");
  lone.note();
  lone.putBack(copy);
  assert.deepEqual(lone.codes(), ["unknown_send"]);
});

test("a job whose command may still arrive is held, also when store and witness agree", () => {
  const lone = new Lone();
  const { world } = lone;
  world.cloud.faults.set(1, "lost_before");
  const plan = world.plan(KV);
  assert.deepEqual(lone.run(plan, world.approve(plan)).unresolved.length, 1);
  world.wait(5);
  lone.note();
  const generation = lone.putBack(lone.disk.copy());
  assert.deepEqual(lone.codes(), ["unknown_send"]);
  assert.equal(lone.opens(generation), "person_needed");
  assert.equal(world.journal.holder(`${PLACE.project} ${PLACE.environment} ${PLACE.account}`), plan.planDigest, "the environment is not given away");
});

test("the witness lives in files, and a changed or missing line of it stops everything", () => {
  const root = mkdtempSync(join(tmpdir(), "gefi-witness-"));
  try {
    const lone = new Lone(new FileStore(root));
    lone.note();
    lone.note();
    const generation = lone.putBack(lone.disk.copy());
    assert.equal(new RestoreGate(new FileStore(root), PLACE).closed(), "restore_not_reconciled");
    assert.equal(lone.opens(generation), null);
    assert.equal(new RestoreGate(new FileStore(root), PLACE).closed(), null);
    // Another environment on the same witness is not concerned.
    assert.equal(new RestoreGate(new FileStore(root), { ...PLACE, environment: "staging" }).generation(), 0);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
  const witness = new Disk();
  const lone = new Lone(witness);
  lone.note();
  lone.note();
  const whole = witness.copy();
  const [first, second] = [...whole.keys()];
  witness.putBack(new Map([[second!, whole.get(second!)!]]));
  refuses("witness_damaged", () => lone.gate.noted());
  witness.putBack(new Map([[first!, whole.get(first!)!.replace('"epoch":1', '"epoch":2')]]));
  refuses("witness_damaged", () => lone.gate.noted());
  witness.putBack(new Map([[first!, whole.get(second!)!]])); // A true record, and the one before it was cut away.
  refuses("witness_damaged", () => lone.gate.noted());
});

test("a record holds digests and names, and nothing that a state contains", () => {
  const lone = new Lone();
  lone.world.cloud.meddle("ref-queue", { state: { name: "canary-name-1", retentionSeconds: 987_654, deliveryDelaySeconds: 0 } });
  const text = JSON.stringify(lone.gate.note(lone.now(), lone.world.now));
  for (const value of ["canary-name-1", "987654", "SIGNING_SEED", "worker-a.demo.example"]) assert.equal(text.includes(value), false, value);
});

test("Session C's evidence decides whether a reading may be used", async () => {
  const HOUR = 3_600_000;
  const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
  const cloud = demoCloud();
  const log = new History({ store: new Snapshots(), maxAgeMs: 24 * HOUR });
  const first = (await scan({ cloud })).snapshot;
  log.append(first);
  cloud.fault = ({ operation }) => (operation === "queues.list" ? fail("timeout") : undefined);
  log.append((await scan({ cloud, clock: fixedClock(EPOCH + HOUR) })).snapshot);
  const [worker, queue] = [find(first, "worker").ref, find(first, "queue", "queue-a").ref];
  const evidence = (ref: string, hours: number): ResourceEvidence => resourceEvidence(log, ref as never, at(hours));

  const change = (ref: string) => ({ ref, expected: { state: {} } }) as never;
  const problems = (ref: string, hours: number): readonly string[] => usablePreflight((item) => evidence(item, hours))(change(ref), null as never, null as never, START, null as never);
  assert.deepEqual(problems(worker, 1), []);
  assert.deepEqual(problems(worker, 48), ["inventory_stale", "serving_unknown"]);
  assert.deepEqual(problems(queue, 0), []);
  assert.deepEqual(problems(queue, 1), ["state_not_observed"], "the second scan could not read it");
  assert.deepEqual(usablePreflight(() => ({ ...evidence(queue, 1), state: "absent" }))(change(queue), null as never, null as never, START, null as never), ["target_missing"]);
  assert.deepEqual(usablePreflight(() => evidence(queue, 1))({ expected: null } as never, null as never, null as never, START, null as never), [], "a new resource has no reading");

  assert.deepEqual(usablePreflight(() => ({ ...evidence(queue, 0), usable: false }))(change(queue), null as never, null as never, START, null as never), ["state_not_observed"]);

  const seen = { ...new World().cloud.observe("ref-a")!, ref: worker, state: { active: [{ version: "v-1", percent: 100 }] } };
  const joined = (gaps: readonly string[]): Joined => ({ observe: () => seen, gaps: () => gaps, names: () => ["v-1"], versions: () => [], named: () => null }) as unknown as Joined;
  const good = sightOf(worker, evidence(worker, 1), joined([]), {});
  assert.deepEqual([good.usable, good.versions, good.active, good.snapshot, good.observedAt], [true, ["v-1"], ["v-1"], log.versions[1]!.digest, evidence(worker, 1).observedAt]);
  assert.equal(sightOf(worker, evidence(worker, 1), joined(["version_evidence_missing"]), {}).usable, true, "a missing record is a finding of its own");
  for (const gap of ["versions_not_read_in_full", "version_order_unknown", "version_not_named", "serving_unknown"]) {
    assert.deepEqual([sightOf(worker, evidence(worker, 1), joined([gap]), {}).usable, sightOf(worker, evidence(worker, 1), joined([gap]), {}).versions], [false, null], gap);
  }
  assert.equal(sightOf(worker, evidence(worker, 48), joined([]), {}).usable, false, "too old");
  assert.deepEqual([sightOf(queue, evidence(queue, 1), joined([]), {}).usable, sightOf(queue, { ...evidence(queue, 1), state: "absent" }, joined([]), {}).kind], [false, "absent"]);
});

test("a history of migrations counts only when it is the beginning of the reviewed files", () => {
  const files = new World().journals["ref-db"]!;
  const names = files.migrations.map((item) => item.name);
  assert.deepEqual(positionOf({ applied: names.slice(0, 2) }, files), { position: 2, digest: files.prefixes[2]! });
  assert.deepEqual(positionOf({ applied: [] }, files), { position: 0, digest: null }, "read, and empty");
  assert.equal(positionOf({ name: "db-a" }, files), null, "not read is not empty");
  assert.equal(positionOf({ applied: [names[1]!] }, files), null);
  assert.equal(positionOf({ applied: names }, undefined), null);
});

test("nothing here opens a connection", () => {
  const connect = mock.method(net.Socket.prototype, "connect", () => { throw new Error("a connection was opened"); });
  try {
    const lone = new Lone();
    lone.note();
    assert.equal(lone.opens(lone.putBack(lone.disk.copy())), null);
    assert.equal(connect.mock.callCount(), 0);
  } finally {
    connect.mock.restore();
  }
  assert.equal(later(START, 0), START);
});

test("repeat restore is detected from the opening even before the next note", () => {
  const witness = new MemoryStore();
  const lone = new Lone(witness);
  const { world } = lone;
  lone.note();
  const before = lone.disk.copy();
  const plan = world.plan(KV);
  assert.equal(lone.run(plan, world.approve(plan)).state, "verified");
  const generation = lone.putBack(lone.disk.copy());
  assert.equal(lone.opens(generation), null);
  const restarted = new RestoreGate(witness, PLACE);
  assert.equal(restarted.watch(world.journal, world.now), false);

  // The opening is a prefix. A write after it is allowed even if the host has not issued a note yet.
  world.wait(1);
  const next = world.plan([{ ...KV[0], desired: { name: "cache-c" } }]);
  assert.equal(lone.run(next, world.approve(next)).state, "verified");
  assert.equal(restarted.watch(world.journal, world.now), false);

  lone.disk.putBack(before);
  world.journal = new Journal(lone.disk);
  assert.equal(restarted.watch(world.journal, world.now), true);
  assert.deepEqual([restarted.generation(), restarted.closed()], [2, "restore_not_reconciled"]);
  world.authority.currentEpoch++;
  const attempt = restarted.open(2, () => lone.now(), world.authority, () => world.now);
  assert.equal(attempt.reason, "person_needed");
  assert.ok(attempt.reconciliation?.findings.some(({ code, about }) => code === "backup_stale" && about === plan.planDigest));
  refuses("restore_not_reconciled", () => lone.run(next, world.approve(next)));
  assert.equal(world.cloud.commands, 2);
});

test("the opening and its restart checkpoint appear together if publication is interrupted", (t) => {
  for (const boundary of ["before", "after"] as const) {
    const folder = mkdtempSync(join(tmpdir(), "gefi-opening-"));
    t.after(() => rmSync(folder, { recursive: true, force: true }));
    const disk = new FileStore(folder);
    const fault: Store = {
      get: (name) => disk.get(name), list: (name) => disk.list(name),
      putOnce(name, value) {
        const opening = name.startsWith("opened/");
        if (opening && boundary === "before") throw new Error("opening interrupted");
        const saved = disk.putOnce(name, value);
        if (opening) throw new Error("opening interrupted");
        return saved;
      },
    };
    const lone = new Lone(fault);
    const { world } = lone;
    lone.note();
    const before = lone.disk.copy();
    const plan = world.plan(KV);
    assert.equal(lone.run(plan, world.approve(plan)).state, "verified");
    const generation = lone.putBack(lone.disk.copy());
    assert.throws(() => lone.opens(generation), /opening interrupted/);
    const restarted = new RestoreGate(new FileStore(folder), PLACE);
    const reopen = () => restarted.open(generation, () => lone.now(), world.authority, () => world.now);
    if (boundary === "before") {
      assert.equal(restarted.closed(), "restore_not_reconciled");
      assert.equal(restarted.noted()?.generation, 0);
      assert.equal(reopen().state, "open");
    } else {
      const confirmed = restarted.open(generation, () => { throw new Error("already opened"); }, world.authority, () => world.now);
      assert.equal(confirmed.state, "open");
    }

    assert.equal(restarted.noted()?.jobs[0]?.head, world.journal.read(plan.planDigest).at(-1)?.digest);
    assert.equal(world.cloud.commands, 1);
    lone.disk.putBack(before);
    assert.equal(restarted.watch(world.journal, world.now), true);
    assert.equal(restarted.closed(), "restore_not_reconciled");
  }
});

test("a restore beginning during the final health observation preserves the environment holder", () => {
  const lone = new Lone();
  const { world, gate } = lone;
  const plan = world.plan(world.releaseOf([100]));
  const finalTarget = plan.changes.at(-1)!.ref;
  const normalHealth = world.cloud.health.bind(world.cloud);
  world.cloud.health = (ref, version) => {
    if (ref === finalTarget) gate.begin("restorer", world.now);
    return normalHealth(ref, version);
  };
  const report = lone.run(plan, world.approve(plan));
  assert.deepEqual([report.state, report.waiting, world.cloud.commands], ["verifying", "restore_not_reconciled", 4]);
  assert.equal(world.journal.holder(`${PLACE.project} ${PLACE.environment} ${PLACE.account}`), plan.planDigest);
  assert.equal(world.journal.read(plan.planDigest).some(({ to }) => to === "verified"), false);
});

test("a legacy opening can become a prefix when the host writes a new note", () => {
  const saved = new MemoryStore();
  const witness: Store = {
    get: (name) => saved.get(name), list: (name) => saved.list(name),
    putOnce(name, value) {
      if (!name.startsWith("opened/")) return saved.putOnce(name, value);
      // Serialize the previous opening shape.
      const { checkpoint: _checkpoint, digest: _digest, ...body } = JSON.parse(value) as JsonObject;
      return saved.putOnce(name, canonical({ ...body, digest: digest(body) }));
    },
  };
  const lone = new Lone(witness);
  const { world } = lone;
  lone.note();
  const generation = lone.putBack(lone.disk.copy());
  assert.equal(lone.opens(generation), null);
  const restarted = new RestoreGate(saved, PLACE);
  assert.equal(restarted.watch(world.journal, world.now), false, "an exact legacy journal still matches");
  lone.note();
  world.wait(1);
  const next = world.plan(KV);
  assert.equal(lone.run(next, world.approve(next)).state, "verified");
  assert.equal(restarted.watch(world.journal, world.now), false, "the current-generation note proves the prefix");
});
