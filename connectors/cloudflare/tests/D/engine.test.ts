import assert from "node:assert/strict";
import { mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { digest } from "../../plans/core.ts";
import { Crash, CrashingStore, World } from "../../release/certification/world.ts";
import { runJob } from "../../release/engine.ts";
import { FileStore, Journal, MemoryStore, TRANSITIONS } from "../../release/journal.ts";
import type { Entry, State, Store } from "../../release/journal.ts";
import { proposeRecovery } from "../../release/recovery.ts";
import { copy, refuses } from "./helpers.ts";

const KV = { ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } } as const;
const JOB = digest("job");
const entry = (from: State | null, to: State): Entry => ({ at: "2026-01-01T00:00:00Z", from, to, reason: "test", step: null, change: null, facts: {} });

function onDisk(work: (root: string) => void): void {
  const root = mkdtempSync(join(tmpdir(), "journal-"));
  try {
    work(root);
  } finally {
    rmSync(root, { recursive: true });
  }
}

test("a crash at any receipt, before or after it is stored, never sends a command twice", () => {
  const calm = new World();
  const receipts = calm.approved(calm.releaseOf([10, 100])).report.receipts;
  let crashes = 0;
  for (const when of ["before", "after"] as const) {
    for (let at = 1; ; at++) {
      const world = new World();
      const store = new MemoryStore();
      const plan = world.plan(world.releaseOf([10, 100]));
      const envelope = world.approve(plan);
      world.journal = new Journal(new CrashingStore(store, at, when));
      try {
        world.run(plan, envelope);
        break; // No receipt has this number any more.
      } catch (error) {
        assert.ok(error instanceof Crash);
        crashes++;
      }
      world.journal = new Journal(store);
      const report = world.run(plan, envelope);
      assert.ok(["verified", "failed"].includes(report.state), `${when} ${at}: ${report.state}`);
      if (report.state === "failed") assert.ok(report.reason === "effect_not_observed" && report.unresolved.length === 1);
      assert.ok([...world.cloud.effects.values()].every((count) => count === 1));
      assert.equal(world.journal.holder("demo-gefi dev acct-a"), report.state === "verified" ? null : plan.planDigest);
    }
  }
  assert.equal(crashes, 2 * receipts);
});

test("a process that stops after `dispatched` finds out by reading, and never sends again", () => {
  const world = new World();
  const store = new MemoryStore();
  const plan = world.plan([KV]);
  const envelope = world.approve(plan);
  world.journal = new Journal(new CrashingStore(store, 6, "after"));
  assert.throws(() => world.run(plan, envelope), Crash);
  world.journal = new Journal(store);
  const report = world.run(plan, envelope);
  assert.deepEqual([report.state, report.reason, world.cloud.commands], ["failed", "effect_not_observed", 0]);
});

test("storage creates reconcile a lost reply once and reject a separate plan with the old precondition", () => {
  const cases = [
    { ref: "ref-new-db", kind: "d1_database", action: "create", region: "eu", desired: { name: "db-new", region: "eu", readReplication: "disabled" } },
    { ref: "ref-new-bucket", kind: "r2_bucket", action: "create", region: "eu", desired: { name: "bucket-new", region: "eu", storageClass: "Standard", publicAccess: false } },
    { ref: "ref-new-queue", kind: "queue", action: "create", desired: { name: "queue-new", retentionSeconds: 345_600, deliveryDelaySeconds: 0 } },
    KV,
  ] as const;
  for (const change of cases) {
    const world = new World();
    const competing = world.plan([change]);
    const oldApproval = world.approve(competing);
    world.wait(1);
    const plan = world.plan([change]);
    assert.notEqual(plan.planDigest, competing.planDigest);
    assert.equal(plan.changes[0]?.expected, null);

    world.cloud.faults.set(1, "lost_after");
    const approval = world.approve(plan);
    const first = world.run(plan, approval);
    assert.equal(first.state, "verified", change.kind);
    const created = world.cloud.observe(change.ref);
    assert.ok(created, change.kind);
    const repeat = world.run(plan, approval);
    assert.equal(repeat.state, "verified");
    assert.equal(repeat.receipts, first.receipts);

    const blocked = world.run(competing, oldApproval);
    assert.ok((world.journal.read(blocked.job).at(-1)?.facts["blockers"] as readonly { code: string }[] | undefined)?.some((item) => item.code === "already_exists"), change.kind);
    assert.equal(blocked.state, "failed");
    assert.deepEqual(world.cloud.observe(change.ref), created);
    assert.deepEqual([world.cloud.commands, [...world.cloud.effects.values()]], [1, [1]], change.kind);
  }
});

test("the journal on disk continues in a new process and shows every kind of damage", () => onDisk((root) => {
  const world = new World({ store: new FileStore(root) });
  const { plan, report } = world.approved([KV]);
  const again = new Journal(new FileStore(root));
  assert.equal(again.read(plan.planDigest).at(-1)!.digest, report.head);
  const folder = join(root, "jobs", plan.planDigest);
  assert.deepEqual(readdirSync(root).filter((name) => name.startsWith("draft")), []);
  const file = join(folder, "000003");
  const text = readFileSync(file, "utf8");
  for (const damage of [text.replace("needs_D", "needs_X"), text.slice(0, 40), "{}", ""]) {
    writeFileSync(file, damage);
    refuses("journal_damaged", () => again.read(plan.planDigest));
  }
  rmSync(file);
  refuses("journal_damaged", () => again.read(plan.planDigest));
}));

test("two writers of one receipt: one wins, the other is told", () => {
  for (const make of [(): Store => new MemoryStore()]) {
    const store = make();
    // The second writer appends after the first one has read.
    let raced = false;
    const racing: Store = {
      get: (key) => store.get(key), list: (folder) => store.list(folder),
      putOnce: (key, value) => {
        if (!raced && key.endsWith("000002")) {
          raced = true;
          new Journal(store).append(JOB, entry("planned", "validated"));
        }
        return store.putOnce(key, value);
      },
    };
    const journal = new Journal(racing);
    journal.append(JOB, entry(null, "planned"));
    refuses("journal_conflict", () => journal.append(JOB, entry("planned", "validated")));
    assert.equal(journal.read(JOB).length, 2);
  }
  onDisk((root) => {
    const store = new FileStore(root);
    assert.deepEqual([store.putOnce(`jobs/${JOB}/000001`, "a"), store.putOnce(`jobs/${JOB}/000001`, "b"), store.get(`jobs/${JOB}/000001`)], [true, false, "a"]);
    refuses("journal_key_invalid", () => store.putOnce("jobs/../../x", "a"));
  });
});

test("no state is left by a step that is not in the table", () => {
  const paths: Record<string, State[]> = {
    planned: ["planned"], validated: ["planned", "validated"], failed: ["planned", "failed"], halted: ["planned", "halted"],
    recovering: ["planned", "failed", "recovering"], awaiting_approval: ["planned", "validated", "awaiting_approval"],
    authorized: ["planned", "validated", "awaiting_approval", "authorized"], dispatched: ["planned", "validated", "awaiting_approval", "authorized", "dispatched"],
    verifying: ["planned", "validated", "awaiting_approval", "authorized", "dispatched", "verifying"],
    unknown_effect: ["planned", "validated", "awaiting_approval", "authorized", "dispatched", "unknown_effect"],
    verified: ["planned", "validated", "awaiting_approval", "authorized", "dispatched", "verifying", "verified"],
  };
  const states = Object.keys(TRANSITIONS) as State[];
  assert.deepEqual(Object.keys(paths).sort(), [...states].sort());
  for (const from of states) {
    for (const to of states) {
      const journal = new Journal(new MemoryStore());
      paths[from]!.forEach((state, index) => journal.append(JOB, entry(index === 0 ? null : paths[from]![index - 1]!, state)));
      if (TRANSITIONS[from].includes(to)) journal.append(JOB, entry(from, to));
      else refuses("transition_refused", () => journal.append(JOB, entry(from, to)));
    }
  }
});

test("only a provider that says it is simulated is used, and only an unchanged plan", () => {
  const world = new World();
  const plan = world.plan([KV]);
  const reads = world.cloud.reads;
  const live = new Proxy(world.cloud, { get: (target, key) => (key === "simulated" ? false : Reflect.get(target, key, target)) });
  refuses("live_provider_refused", () => runJob(plan, [], { ...world.ports(), provider: live as never }));
  refuses("plan_changed", () => runJob({ ...copy(plan), account: "acct-b" }, [], world.ports()));
  assert.equal(world.cloud.reads, reads);
});

test("a recovery that sent nothing keeps the environment, because the release is still broken", () => {
  const world = new World();
  world.cloud.unhealthy.set("ref-a", { ok: false });
  const broken = world.approved(world.releaseOf([10, 100]));
  world.cloud.unhealthy.clear();
  const back = (): ReturnType<World["plan"]> => world.plan(proposeRecovery(broken.plan, broken.report, world.cloud).changes, { dataRecoveryPlan: digest("data") });
  const first = back();
  world.run(first);
  const envelope = world.approve(first, { recovers: broken.plan.planDigest });
  world.cloud.meddle("ref-a", {}); // Somebody else is quicker than the approval.
  const report = world.run(first, envelope);
  assert.deepEqual([report.state, report.reason, report.landed.length], ["failed", "remote_changed", 0]);
  const other = world.plan([KV]);
  assert.equal(world.run(other, world.approve(other)).waiting, "release_in_progress");
  // The next attempt names the recovery that failed, and then the environment is free.
  world.wait(1);
  const second = back();
  assert.equal(world.run(second, world.approve(second, { recovers: first.planDigest })).state, "verified");
  assert.equal(world.active("ref-a"), "old:100");
  assert.equal(world.run(other, world.approve(other)).state, "verified");
});

test("a recovery never reduces prior split traffic to its first version", () => {
  const world = new World();
  world.cloud.unhealthy.set("ref-a", { ok: false });
  const { plan, report } = world.approved(world.releaseOf([10, 100]));
  const [worker, ...other] = plan.changes;
  const before = worker!.expected!;
  const active = [{ version: "ref-version-a1", percent: 60 }, { version: "ref-version-older", percent: 40 }];
  const altered = { ...plan, changes: [{ ...worker!, expected: { ...before, state: { active } } }, ...other] };
  const proposal = proposeRecovery(altered, report, world.cloud);
  assert.deepEqual(proposal.changes, []);
  assert.deepEqual(proposal.manual, [{ change: "ref-a", reason: "previous_traffic_not_representable" }]);
});

test("a job that lost the environment to its recovery sends nothing more", () => {
  const world = new World();
  world.cloud.after.set(2, () => {
    // Between our command and our next one, an operator hands the environment over.
    assert.ok(world.journal.claim("demo-gefi dev acct-a", JOB, world.journal.holder("demo-gefi dev acct-a")));
  });
  const { report } = world.approved(world.releaseOf([10, 100]));
  assert.deepEqual([report.state, report.reason, world.cloud.commands], ["failed", "environment_taken_over", 2]);
  assert.equal(world.journal.holder("demo-gefi dev acct-a"), JOB);
});

test("a job at work cannot be recovered from under its owner", () => {
  const world = new World();
  const dns = world.plan([{ ref: "ref-dns", kind: "dns_record", action: "update", desired: { type: "CNAME", name: "app.demo.example", content: "worker-b.demo.example", ttl: 120, proxied: true } }]);
  assert.equal(world.run(dns, world.approve(dns)).waiting, "propagation_pending");
  const other = world.plan([KV]);
  assert.equal(world.run(other, world.approve(other, { recovers: dns.planDigest })).waiting, "earlier_job_still_at_work");
});

test("a late command after an unsure end finds the environment still held", () => {
  const world = new World();
  world.cloud.faults.set(1, "late");
  const { plan, report } = world.approved([KV]);
  assert.deepEqual([report.reason, report.unresolved], ["effect_not_observed", ["ref-new-kv apply"]]);
  world.cloud.deliverLate();
  assert.equal(world.cloud.observe("ref-new-kv") !== null, true);
  assert.equal(world.journal.holder("demo-gefi dev acct-a"), plan.planDigest);
  assert.deepEqual(proposeRecovery(plan, report, world.cloud).manual, [{ change: "ref-new-kv", reason: "effect_unknown" }]);
});

test("a resource that somebody else made under our name is not taken for ours", () => {
  const world = new World();
  const plan = world.plan([KV]);
  const kv = world.cloud.observe("ref-kv")!;
  world.cloud.faults.set(1, "lost_before");
  world.cloud.after.set(1, () => world.cloud.meddle("ref-new-kv", { ...kv, ref: "ref-new-kv", state: { name: "fresh" }, dependents: [] }));
  const report = world.run(plan, world.approve(plan));
  // Ours may still arrive once theirs is gone, so the environment is not given to anybody.
  assert.deepEqual([report.reason, report.unresolved, world.journal.holder("demo-gefi dev acct-a")], ["made_by_somebody_else", ["ref-new-kv apply"], plan.planDigest]);
});

test("receipts and reports hold no approval text, signature or provider answer", () => {
  const world = new World();
  const plan = world.plan([KV]);
  const envelope = world.approve(plan)[0]!;
  const report = world.run(plan, [envelope]);
  const text = JSON.stringify([world.journal.read(plan.planDigest), report]);
  assert.equal(text.includes(envelope.signature), false);
  assert.equal(text.includes(String((envelope.payload as { nonce: string }).nonce)), false);
  assert.deepEqual([report.integration, report.qualifies, report.claims.live], ["simulated", false, false]);
});
