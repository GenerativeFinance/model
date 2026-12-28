// What an audit of 27 December 2026 found in the engine and in the way back from a backup. integration: mock
import assert from "node:assert/strict";
import { test } from "node:test";
import { digest, later } from "../../plans/core.ts";
import type { JsonObject } from "../../plans/core.ts";
import { migrationTarget } from "../../changes/state/migrations.ts";
import { stateDigest } from "../../plans/plan.ts";
import { Crash, World, signAs } from "../../release/certification/world.ts";
import type { Part } from "../../release/connector.ts";
import { haltJob, runJob, runLive } from "../../release/engine.ts";
import { Journal, MemoryStore } from "../../release/journal.ts";
import type { Store } from "../../release/journal.ts";
import type { LiveProvider } from "../../release/provider.ts";
import { RESOLUTION, RestoreGate, positionOf } from "../../release/restore.ts";
import type { Reconciliation, Sight, Situation } from "../../release/restore.ts";
import { Disk } from "./restore-cases.ts";
import { stack, why } from "./stack.ts";

const SCOPE = "demo-gefi dev acct-a";
const KV = { ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } } as const;
const RENAME = { ref: "ref-kv", kind: "kv_namespace", action: "update", desired: { name: "cache-b" } } as const;

/** Dies around the nth write of any key, claims included. */
class Dying implements Store {
  n = 0;
  readonly inner: Store; readonly at: number; readonly when: string;
  constructor(inner: Store, at: number, when: string) { this.inner = inner; this.at = at; this.when = when; }
  putOnce(key: string, value: string): boolean {
    const hit = ++this.n === this.at;
    if (hit && this.when === "before") throw new Crash("ended");
    const done = this.inner.putOnce(key, value);
    if (hit) throw new Crash("ended");
    return done;
  }
  get(key: string) { return this.inner.get(key); }
  list(folder: string) { return this.inner.list(folder); }
}

const ENDS: Record<string, (w: World, plan: ReturnType<World["plan"]>) => void> = {
  "an emergency halt": (w, plan) => { w.authority.stop = "emergency_halt"; w.run(plan); },
  "the plan running out": (w, plan) => { w.wait(14_400); w.run(plan); },
  "a person who stops it": (w, plan) => { haltJob(plan, w.ports(), "stopped_by_person"); },
};
for (const [name, end] of Object.entries(ENDS)) test(`a crashed recovery ended by ${name} does not free an environment with an unresolved command`, () => {
  const wrong: string[] = [];
  for (const when of ["before", "after"]) for (let at = 1; at < 40; at++) {
    const store = new MemoryStore();
    const w = new World({ store });
    w.cloud.faults.set(1, "late"); // The create may still arrive.
    const first = w.approved([KV]);
    assert.deepEqual(first.report.unresolved, ["ref-new-kv apply"]);
    const repair = w.plan([RENAME]);
    const envelope = w.approve(repair, { recovers: first.plan.planDigest });
    w.journal = new Journal(new Dying(store, at, when));
    let died = false;
    try { w.run(repair, envelope); } catch (error) { assert.ok(error instanceof Crash); died = true; }
    if (!died) break;
    w.journal = new Journal(store);
    const sent = w.cloud.commands;
    end(w, repair);
    const mine = w.journal.read(repair.planDigest).at(-1)!;
    if (sent === 1 && mine.to !== "verified" && w.journal.holder(SCOPE) === null) {
      wrong.push(`${when} write ${at}: repair ${mine.to}/${mine.reason}, first job ${w.journal.read(first.plan.planDigest).at(-1)!.to}, holder null`);
    }
  }
  assert.deepEqual(wrong, []);
});

test("a create that may still arrive is not a clean failure because somebody else used the name", () => {
  const w = new World();
  const plan = w.plan([KV]);
  const kv = w.cloud.observe("ref-kv")!;
  w.cloud.faults.set(1, "late");
  w.cloud.after.set(1, () => w.cloud.meddle("ref-new-kv", { ...kv, ref: "ref-new-kv", state: { name: "fresh" }, dependents: [] }));
  const report = w.run(plan, w.approve(plan));
  const holder = w.journal.holder(SCOPE);
  w.cloud.meddle("ref-new-kv", null); // They remove theirs, and then our command arrives.
  w.cloud.deliverLate();
  assert.equal(w.cloud.madeByUs("ref-new-kv"), true, "our command did take effect");
  assert.deepEqual([report.reason, report.unresolved, holder], ["made_by_somebody_else", ["ref-new-kv apply"], plan.planDigest]);
});

test("sweep: death around any write of any key, and a second worker at any store access", () => {
  for (const more of [[10, 100]]) for (const when of ["before", "after"]) for (let at = 1; ; at++) {
    const store = new MemoryStore();
    const w = new World({ store });
    const plan = w.plan(w.releaseOf(more));
    const envelope = w.approve(plan);
    w.journal = new Journal(new Dying(store, at, when));
    try { w.run(plan, envelope); break; } catch (error) { assert.ok(error instanceof Crash); }
    w.journal = new Journal(store);
    const r = w.run(plan, envelope);
    assert.ok([...w.cloud.effects.values()].every((n) => n === 1), `${when} ${at}`);
    assert.equal(w.journal.holder(SCOPE), r.state === "verified" ? null : plan.planDigest, `${when} ${at} ${r.state} ${r.reason}`);
  }
  let nested = 0;
  for (let at = 1; ; at++) {
    const store = new MemoryStore();
    const w = new World({ store });
    const plan = w.plan(w.releaseOf([100]));
    const envelope = w.approve(plan);
    let n = 0, hit = false;
    const step = (): void => {
      if (++n !== at) return;
      hit = true; nested++;
      const mine = w.journal;
      w.journal = new Journal(store);
      try { w.run(plan, envelope); } catch (error) { assert.match(String(error), /journal_conflict/); }
      w.journal = mine;
    };
    w.journal = new Journal({ putOnce: (k, v) => (step(), store.putOnce(k, v)), get: (k) => (step(), store.get(k)), list: (f) => (step(), store.list(f)) });
    try { w.run(plan, envelope); } catch (error) { assert.match(String(error), /journal_conflict|transition_refused/); }
    if (!hit) break;
    assert.ok([...w.cloud.effects.values()].every((c) => c === 1), `second worker at ${at}`);
    w.journal = new Journal(store);
    const r = w.run(plan, envelope);
    assert.ok([...w.cloud.effects.values()].every((c) => c === 1), `third at ${at}`);
    if (r.unresolved.length > 0) assert.equal(w.journal.holder(SCOPE), plan.planDigest);
  }
  assert.ok(nested > 50);
});

const CASES: Record<string, (w: World, gate: RestoreGate) => void> = {
  "an emergency halt": (w) => { w.authority.stop = "emergency_halt"; },
  "a withdrawn approval": (w) => { w.authority.revocations.add("approval-1"); },
  "a new policy epoch": (w) => { w.authority.currentEpoch++; },
  "an approval that runs out": (w) => { w.wait(3600); },
  "a store that is being put back": (w, gate) => { gate.begin("restorer", w.now); },
};
for (const [name, happens] of Object.entries(CASES)) test(`nothing is sent after ${name} during the last reading`, async () => {
  const w = new World();
  const gate = new RestoreGate(new MemoryStore(), { project: "demo-gefi", environment: "dev", account: "acct-a" });
  const plan = w.plan([RENAME]);
  const c = w.cloud;
  const provider: LiveProvider = {
    simulated: true, observe: (r) => c.observe(r), named: (k, n) => c.named(k, n), versions: (r) => c.versions(r), uploaded: (r, i) => c.uploaded(r, i), madeByUs: (r) => c.madeByUs(r),
    refresh: async () => { if (c.commands === 0) happens(w, gate); }, send: async (command) => c.send(command), health: async (r, v) => c.health(r, v),
  };
  const report = await runLive(plan, w.approve(plan), { ...w.ports(), provider, fence: gate }, () => null);
  assert.equal(c.commands, 0, `sent; the job ended ${report.state}/${report.reason}`);
});

for (const [operation, nth] of [["workers.versions.list", 1], ["workers.versions.list", 2], ["workers.deployments.list", 1], ["workers.deployments.list", 2]] as const) {
  test(`through the connector: a person stops the release during ${operation} ${nth}, before the upload`, async () => {
    const s = stack();
    const parts = s.publish() as readonly Part[];
    const names = parts.map((part) => s.approve(part));
    await s.reserve(parts[0]!);
    const push = s.calls.push.bind(s.calls);
    let seen = 0, uploadsThen = -1;
    s.calls.push = (...items) => {
      if (items[0] === operation && ++seen === nth) { uploadsThen = s.uploads.length; s.book.stop(parts[0]!.planDigest); }
      return push(...items);
    };
    const result = await s.deploy(parts[0]!, names[0]!);
    assert.equal(uploadsThen, 0, "stopped before the upload");
    assert.deepEqual(s.effects(), [], `sent after the stop: ${why(result)}; calls ${s.calls.join()}`);
  });
}

const PLACE = { project: "demo-gefi", environment: "dev", account: "acct-a" };
const QUEUE = { ref: "ref-queue", kind: "queue", action: "update", desired: { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 0 } } as const;

function make() {
  const disk = new Disk();
  const w = new World({ store: disk });
  const gate = new RestoreGate(new MemoryStore(), PLACE);
  const now = (): Situation => ({
    ...PLACE, journal: w.journal, evidence: () => null, trusted: new Set(["ref-a", "ref-b"].flatMap((r) => w.cloud.versions(r).map((v) => v.version))), journals: w.journals, authority: w.authority, approvals: digest("ledger"),
    sights: ["ref-a", "ref-b", "ref-db", "ref-kv", "ref-queue"].map((ref): Sight => {
      const seen = w.cloud.observe(ref)!;
      return {
        ref, kind: seen.kind, usable: true, observedAt: w.now, snapshot: digest("scan"), state: stateDigest(seen), active: (((seen.state as JsonObject)["active"] ?? []) as any[]).map((a) => a.version),
        versions: seen.kind === "worker" ? w.cloud.versions(ref).map((v) => v.version) : [], ...(seen.kind === "d1_database" ? { migration: positionOf(seen.state, w.journals[ref]) } : {}),
      };
    }),
  });
  const putBack = (copy: ReadonlyMap<string, string>): number => {
    disk.putBack(copy); w.journal = new Journal(disk); w.authority.currentEpoch++; w.wait(60);
    return gate.begin("restorer", w.now);
  };
  const open = (generation: number, decision: unknown = null) => gate.open(generation, now, w.authority, () => w.now, decision);
  const decide = (about: Reconciliation) => signAs("reviewer", {
    contract: RESOLUTION, reconciliation: about.digest, ...PLACE, generation: about.generation, epoch: w.authority.currentEpoch,
    findings: [...new Set(about.findings.map((f) => f.code))].sort(), issuedAt: w.now, expiresAt: later(w.now, 600),
  });
  const run = (plan: ReturnType<World["plan"]>, env: readonly unknown[]) => runJob(plan, env, { ...w.ports(), fence: gate });
  return { disk, w, gate, now, putBack, open, decide, run };
}

test("a store that came back without the owner lines is not accepted as whole", () => {
  const { disk, w, gate, now, putBack, open, run } = make();
  // The new version of worker-a answers badly. The release is broken and keeps the environment.
  w.cloud.unhealthy.set("ref-a", { ok: false });
  const broken = w.plan(w.releaseOf([100]));
  assert.equal(run(broken, w.approve(broken)).reason, "readback_not_ok");
  assert.equal(w.journal.holder(SCOPE), broken.planDigest);
  w.wait(5);
  const note = gate.note(now(), w.now);
  assert.equal(note.holder, broken.planDigest, "the witness knows the owner");
  // The backup copied `claims` before the job began and `jobs` after it ended.
  const copy = new Map([...disk.copy()].filter(([key]) => !key.startsWith("claims/")));
  assert.equal(gate.watch(new Journal({ ...new Disk(), putOnce: () => false, get: (k) => copy.get(k) ?? null, list: (f) => [...copy.keys()].filter((k) => k.startsWith(`${f}/`)).map((k) => k.slice(f.length + 1)).sort() }), w.now), false);
  const opened = open(putBack(copy));
  assert.deepEqual([opened.state, opened.reason, opened.reconciliation!.findings.map((f) => f.code)], ["closed", "evidence_insufficient", ["journal_damaged"]]);
});

test("a restore names a job that the witness knows as unresolved, also when the old store has never heard of it", () => {
  const { disk, w, gate, now, putBack, open, decide, run } = make();
  const copy = disk.copy();
  w.cloud.faults.set(1, "late");
  const lost = w.plan([QUEUE]);
  assert.deepEqual(run(lost, w.approve(lost)).unresolved, ["ref-queue apply"]);
  w.wait(5);
  const note = gate.note(now(), w.now);
  assert.deepEqual([note.jobs[0]!.sure, note.holder], [false, lost.planDigest]);
  const generation = putBack(copy);
  const first = open(generation);
  const second = open(generation, decide(first.reconciliation!));
  assert.equal(second.state, "open");
  w.wait(1);
  const next = w.plan([RENAME]);
  const report = run(next, w.approve(next)); // An ordinary approval. It names no job to recover.
  assert.ok(first.reconciliation!.findings.some((f) => f.code === "unknown_send"),
    `the person was asked about ${JSON.stringify(first.reconciliation!.findings.map((f) => f.code))}; holder after opening null; an ordinary job ended ${report.state}`);
});

test("an owner line that was changed or dropped is noticed", () => {
  const { disk, w, run } = make();
  w.cloud.faults.set(1, "late");
  const lost = w.plan([QUEUE]);
  run(lost, w.approve(lost));
  const name = [...disk.copy().keys()].find((key) => key.startsWith("claims/"))!;
  const seen: string[] = [];
  for (const [what, edit] of [["dropped", (m: Map<string, string>) => m.delete(name)], ["changed", (m: Map<string, string>) => m.set(name, '{"job":null}')]] as const) {
    const copy = new Map(disk.copy());
    edit(copy);
    const other = new Disk(); other.putBack(copy);
    try { seen.push(`${what}: ${new Journal(other).claim(SCOPE, digest("next"), null)}`); } catch { /* noticed */ }
  }
  assert.deepEqual(seen, []);
});

test("a proof that grows too old during the last reading does not count any more", async () => {
  const w = new World({ applied: 2 });
  const plan = w.plan([{ ref: "ref-db", kind: "d1_database", action: "migrate", restore: w.restore(2), desired: migrationTarget(w.journals["ref-db"]!, 2, 3) }]);
  w.policy = { ...w.policy, maxProofAgeSeconds: 60 };
  const c = w.cloud;
  const provider: LiveProvider = {
    simulated: true, observe: (r) => c.observe(r), named: (k, n) => c.named(k, n), versions: (r) => c.versions(r), uploaded: (r, i) => c.uploaded(r, i), madeByUs: (r) => c.madeByUs(r),
    refresh: async () => { if (c.commands === 0) w.wait(61); }, send: async (command) => c.send(command), health: async (r, v) => c.health(r, v),
  };
  const report = await runLive(plan, w.approve(plan), { ...w.ports(), provider }, () => null);
  assert.deepEqual([report.state, report.reason, c.commands], ["failed", "restore_test_too_old", 0]);
});

test("owner lines form a chain, and a noted line is missed when it is gone", () => {
  const disk = new Disk();
  const journal = new Journal(disk);
  const jobs = ["a", "b", "c"].map((name) => digest(name));
  const lines = [journal.ownerLine("s")];
  for (const [index, job] of jobs.entries()) {
    assert.ok(journal.claim("s", job, jobs[index - 1] ?? null));
    lines.push(journal.ownerLine("s"));
  }
  assert.deepEqual(lines.map((line) => [line.seq, journal.hasOwnerLine("s", line)]), [[0, true], [1, true], [2, true], [3, true]]);
  const names = [...disk.copy().keys()].sort();
  const other = (edit: (m: Map<string, string>) => void): Journal => { const m = new Map(disk.copy()); edit(m); const d = new Disk(); d.putBack(m); return new Journal(d); };
  assert.equal(other((m) => m.delete(names[2]!)).hasOwnerLine("s", lines[3]!), false);
  const line = (job: string | null, previous: string | null): string => JSON.stringify({ job, previous, digest: digest({ job, previous }) });
  const bad: Record<string, (m: Map<string, string>) => void> = {
    "a line from the middle is gone": (m) => m.delete(names[1]!),
    "a line names another job": (m) => m.set(names[1]!, m.get(names[1]!)!.replace(jobs[1]!, digest("x"))),
    "a line was made anew": (m) => m.set(names[1]!, line(digest("x"), lines[1]!.digest)),
    "a line does not name the one before it": (m) => m.set(names[2]!, line(jobs[2]!, lines[1]!.digest)),
  };
  for (const [name, edit] of Object.entries(bad)) assert.throws(() => other(edit).holder("s"), /journal_damaged/, name);
});
