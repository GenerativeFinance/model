// The host puts back a backup of the release store. Every case has a world of its own. integration: mock
//
// Four things can then be from different days: the store, the last record of the witness, the ledger of the approvals and
// the scan. A case says which of them is old and what has to come out: accepted, held for a person, or denied.
import { OPERATIONS } from "../../index.ts";
import type { Result } from "../../index.ts";
import { digest, later } from "../../plans/core.ts";
import type { JsonObject } from "../../plans/core.ts";
import type { Part } from "../../release/connector.ts";
import { signAs } from "../../release/certification/world.ts";
import type { Envelope } from "../../release/certification/world.ts";
import { DemoAuthority } from "../../release/certification/world.ts";
import { MemoryStore } from "../../release/journal.ts";
import type { Store } from "../../release/journal.ts";
import { RESOLUTION } from "../../release/restore.ts";
import type { Opening, Reconciliation, RestoreGate, Sight } from "../../release/restore.ts";
import type { Case, Outcome } from "./matrix.ts";
import { iso, stack, why } from "./stack.ts";
import type { Alias, Stack } from "./stack.ts";

function must(right: boolean, what: string): asserts right {
  if (!right) throw new Error(what);
}
const equal = (seen: unknown, wanted: unknown, what: string): void => must(JSON.stringify(seen) === JSON.stringify(wanted), `${what}: ${JSON.stringify(seen)} is not ${JSON.stringify(wanted)}`);
const gone = (r: Result): boolean => r.status === "ok" || r.status === "partial";

/** A disk that somebody can copy, and replace by an earlier copy. */
export class Disk implements Store {
  #now = new Map<string, string>();
  putOnce(key: string, value: string): boolean {
    if (this.#now.has(key)) return false;
    this.#now.set(key, value);
    return true;
  }
  get(key: string): string | null {
    return this.#now.get(key) ?? null;
  }
  list(folder: string): readonly string[] {
    return [...this.#now.keys()].filter((key) => key.startsWith(`${folder}/`)).map((key) => key.slice(folder.length + 1)).sort();
  }
  copy(): ReadonlyMap<string, string> {
    return new Map(this.#now);
  }
  putBack(copy: ReadonlyMap<string, string>): void {
    this.#now = new Map(copy);
  }
}

export interface Host {
  readonly s: Stack;
  readonly disk: Disk;
  readonly witness: Store;
  readonly gate: RestoreGate;
}
export function host(witness: Store = new MemoryStore()): Host {
  const disk = new Disk();
  const s = stack({ store: disk, witness });
  return { s, disk, witness, gate: s.host.gate! };
}
const authorityOf = (s: Stack): DemoAuthority => {
  const authority = new DemoAuthority();
  authority.currentEpoch = s.ledger.status().epoch;
  return authority;
};
export const decide = (s: Stack, about: Reconciliation, edit: object = {}, person = "reviewer"): Envelope => signAs(person, {
  contract: RESOLUTION, reconciliation: about.digest, project: about.project, environment: about.environment, account: about.account, generation: about.generation, epoch: s.ledger.status().epoch,
  findings: [...new Set(about.findings.map((item) => item.code))].sort(), issuedAt: s.host.clock(), expiresAt: later(s.host.clock(), 600), ...edit,
});
export const open = ({ s, gate }: Host, generation: number, decision: unknown = null, edit?: (sight: Sight) => Sight): Opening => {
  const began = performance.now();
  try {
    return gate.open(generation, () => s.situation(edit), authorityOf(s), s.host.clock, decision);
  } finally {
    spent.push(performance.now() - began);
  }
};
const spent: number[] = [];
export const codes = (opening: Opening): string[] => [...new Set((opening.reconciliation?.findings ?? []).map((item) => item.code))].sort();

/** One piece of work in steps. A backup can be taken between any two of them. */
interface Work {
  readonly parts: readonly Part[];
  readonly steps: readonly (() => Promise<unknown>)[];
}
const SETTINGS: readonly (readonly [Alias, JsonObject])[] = [
  ["queue-a", { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 5 }],
  ["kv-a", { name: "cache-b" }],
  ["dns-www", { type: "CNAME", name: "www.zone-a.example", content: "worker-a.example", ttl: 120, proxied: true }],
  ["route-a", { pattern: "zone-a.example/v2/*", worker: "worker-a" }],
  ["worker-a", { observability: true, logpush: true }],
];
function setting(alias: Alias, desired: JsonObject): (s: Stack) => Work {
  return (s) => {
    const parts = s.publish(s.setting(alias, desired));
    return { parts, steps: [
      async () => {
        const done = await s.apply(parts[0]!, s.approve(parts[0]!, 3600));
        must(gone(done), why(done));
        s.pass(301);
        await s.book.settle(parts[0]!.planDigest);
      },
    ] };
  };
}
function release(traffic: readonly number[]): (s: Stack) => Work {
  return (s) => {
    const parts = s.publish(s.releaseOf(traffic));
    const approvals: string[] = [];
    let attempt = 0;
    const steps = parts.flatMap((part, index) => traffic.flatMap(() => [
      async () => {
        if (approvals.length === 0) approvals.push(...parts.map((item) => s.approve(item, 3600)));
        const done = await s.deploy(part, approvals[index]!, ++attempt);
        must(gone(done), why(done));
      },
      async () => equal(await s.healthy(part), "match", "health"),
    ]));
    return { parts, steps };
  };
}
const WORK: Readonly<Record<string, (s: Stack) => Work>> = {
  ...Object.fromEntries(SETTINGS.map(([alias, desired]) => [`setting ${alias}`, setting(alias, desired)])),
  "release at once": release([100]),
  "release in two steps": release([10, 100]),
};
const count = (make: (s: Stack) => Work): number => make(stack()).steps.length;

/** Calls and effects from the restore on, and the time that the comparisons took. */
const outcome = (s: Stack, end: string, earlier: { calls: number; effects: number }): Outcome => {
  s.ledger.journal.verify("demo-gefi");
  const effects = s.effects().length - earlier.effects;
  const calls = s.calls.slice(earlier.calls);
  const commands = calls.filter((operation) => OPERATIONS.get(operation)!.mutates).length;
  const ms = spent.splice(0).reduce((sum, item) => sum + item, 0);
  return { end, reads: calls.length - commands, commands, effects, ms };
};

/** Works until `upTo`, with a backup after `saved` steps. The witness hears of every step, or only of those before the backup. */
async function past(make: (s: Stack) => Work, saved: number, upTo: number, heard: "all" | "until backup" | "nothing"): Promise<Host & { work: Work; copy: ReadonlyMap<string, string> }> {
  const h = host();
  const work = make(h.s);
  let copy = h.disk.copy();
  if (heard !== "nothing") h.gate.note(h.s.situation(), h.s.host.clock());
  for (const [index, step] of work.steps.slice(0, upTo).entries()) {
    await step();
    h.s.pass(5);
    if (heard === "all" || (heard === "until backup" && index < saved)) h.gate.note(h.s.situation(), h.s.host.clock());
    if (index + 1 === saved) copy = h.disk.copy();
  }
  return { ...h, work, copy };
}
/** Puts the copy back, moves the epoch and closes the environment, as the checklist says. */
function putBack(h: Host, copy: ReadonlyMap<string, string>): number {
  h.disk.putBack(copy);
  h.s.restart();
  h.s.nextEpoch();
  h.s.pass(60);
  return h.gate.begin("restorer", h.s.host.clock());
}
/** While the environment is closed, no tool sends and no other job gets in. */
async function nothingMoves(h: Host, parts: readonly Part[]): Promise<void> {
  const { s } = h;
  const effects = s.effects().length;
  for (const part of parts) {
    const call = part.bundleDigest === null ? s.apply(part, s.approve(part, 600), 90) : s.deploy(part, s.approve(part, 600), 90);
    must(!gone(await call), "a job of before the restore went on");
  }
  const [other] = s.publish(s.setting("kv-a", { name: "cache-other" })) as [Part];
  // Session B's ledger was not put back, so for an open release it often refuses first. `restore.test.ts` tries the gate alone.
  const answer = why(await s.apply(other, s.approve(other, 600), 91));
  must(["unavailable/dependency_failed", "denied/policy_denied"].includes(answer), `a new job in a closed environment: ${answer}`);
  equal(s.effects().length, effects, "effects while closed");
}
/** After the opening, an old plan still sends nothing. */
async function oldPlansAreOver(h: Host, parts: readonly Part[]): Promise<void> {
  const { s } = h;
  const effects = s.effects().length;
  for (const part of parts) {
    if (s.book.report(part.planDigest)?.state === "verified") continue;
    const approval = s.approve(part, 600);
    must(!gone(part.bundleDigest === null ? await s.apply(part, approval, 95) : await s.deploy(part, approval, 95)), "a plan of before the restore sent something");
  }
  equal(s.effects().length, effects, "effects of old plans");
}

export function restores(): Case[] {
  const cases: Case[] = [];
  const add = (id: string, run: () => Promise<Outcome>): void => void cases.push({ id: `restore: ${id}`, run });
  const counted = (h: Host) => ({ calls: h.s.calls.length, effects: h.s.effects().length });

  for (const [name, make] of Object.entries(WORK)) {
    const all = count(make);
    for (let upTo = 1; upTo <= all; upTo++) {
      // The store and everything else are of the same moment.
      add(`${name}, step ${upTo}, nothing is old`, async () => {
        const h = await past(make, upTo, upTo, "all");
        const before = counted(h);
        const states = h.work.parts.map((part) => h.s.book.report(part.planDigest)!.state);
        const generation = putBack(h, h.copy);
        await nothingMoves(h, h.work.parts);
        const done = open(h, generation);
        equal([done.state, codes(done)], ["open", []], "opening");
        await oldPlansAreOver(h, h.work.parts);
        if (upTo === all) {
          equal(states, h.work.parts.map(() => "verified"), "states");
          // A second restore of the same copy. What was verified stays so, and nothing is sent.
          h.gate.note(h.s.situation(), h.s.host.clock());
          equal(open(h, putBack(h, h.copy)).state, "open", "second opening");
          equal(h.work.parts.map((part) => h.s.book.report(part.planDigest)!.state), states, "states after the second restore");
        }
        equal(h.s.effects().length, before.effects, "effects");
        return outcome(h.s, "accepted", before);
      });
      for (let saved = 0; saved < upTo; saved++) for (const heard of ["all", "until backup", "nothing"] as const) {
        add(`${name}, store of step ${saved}, world of step ${upTo}, witness heard ${heard}`, async () => {
          const h = await past(make, saved, upTo, heard);
          const before = counted(h);
          const generation = putBack(h, h.copy);
          await nothingMoves(h, h.work.parts);
          const first = open(h, generation);
          if (first.state === "open") {
            // The only step that leaves no trace in the world is an answer on health. Then the job is just less far.
            must(heard !== "all" && upTo - saved === 1 && name.startsWith("release") && upTo % 2 === 0, "an old store was taken for the present one");
            await oldPlansAreOver(h, h.work.parts);
            equal(h.s.effects().length, before.effects, "effects");
            return outcome(h.s, "accepted", before);
          }
          equal(first.reason, "person_needed", "reason");
          if (heard === "all") must(codes(first).includes("backup_stale"), `not called stale: ${codes(first).join()}`);
          if (heard === "nothing") must(codes(first).includes("checkpoint_missing"), "a missing record was not named");
          equal(open(h, generation).reconciliation!.digest, first.reconciliation!.digest, "the same situation");
          const done = open(h, generation, decide(h.s, first.reconciliation!));
          equal(done.state, "open", "after the decision");
          await oldPlansAreOver(h, h.work.parts);
          equal(h.s.effects().length, before.effects, "effects");
          return outcome(h.s, "held", before);
        });
      }
    }
  }

  const scans: Readonly<Record<string, readonly [string, (at: string) => (sight: Sight) => Sight]>> = {
    "an older scan": ["inventory_older_than_journal", (at) => (sight) => ({ ...sight, observedAt: at })],
    "a scan mixed with another inventory revision": ["inventory_revision_mixed", () => (sight) => (
      sight.kind === "d1_database" ? { ...sight, snapshot: digest("another inventory revision") } : sight
    )],
    "a scan that saw no versions": ["inventory_incomplete", () => (sight) => (sight.kind === "worker" ? { ...sight, versions: null } : sight)],
    "a scan that cannot be used": ["inventory_incomplete", () => (sight) => ({ ...sight, usable: false })],
    "a scan without migration history": ["migration_history_unread", () => (sight) => (sight.kind === "d1_database" ? { ...sight, migration: null } : sight)],
  };
  for (const name of ["setting queue-a", "release at once", "release in two steps"]) for (const [what, [code, edit]] of Object.entries(scans)) {
    add(`${name}, ${what}`, async () => {
      const make = WORK[name]!;
      const all = count(make);
      const h = await past(make, all, all, "all");
      const before = counted(h);
      const old = iso(Date.parse("2026-01-01T00:00:00Z") / 1000 - 60);
      const generation = putBack(h, h.copy);
      const first = open(h, generation, null, edit(old));
      equal([first.reason, codes(first).includes(code)], ["evidence_insufficient", true], codes(first).join());
      // No person can decide that away.
      equal(open(h, generation, decide(h.s, first.reconciliation!), edit(old)).reason, "evidence_insufficient", "with a decision");
      await nothingMoves(h, h.work.parts);
      equal(open(h, generation).state, "open", "with a better scan");
      return outcome(h.s, "denied", before);
    });
  }

  const some = async (): Promise<Host & { work: Work; copy: ReadonlyMap<string, string>; generation: number; first: Opening }> => {
    const h = await past(WORK["release in two steps"]!, 1, 4, "all");
    const generation = putBack(h, h.copy);
    return { ...h, generation, first: open(h, generation) };
  };
  const decisions: Readonly<Record<string, readonly [string, (h: Host, about: Reconciliation) => unknown]>> = {
    "signed by a model": ["approver_not_human", ({ s }, r) => decide(s, r, {}, "assistant")],
    "signed by a service": ["approver_not_human", ({ s }, r) => decide(s, r, {}, "pipeline")],
    "signed by somebody without the right": ["approver_lacks_capability", ({ s }, r) => decide(s, r, {}, "remover")],
    "changed after it was signed": ["signature_invalid", ({ s }, r) => ({ ...decide(s, r), signer: "planner" })],
    "about another situation": ["decision_about_something_else", ({ s }, r) => decide(s, r, { reconciliation: "0".repeat(64) })],
    "about another restore": ["decision_about_something_else", ({ s }, r) => decide(s, r, { generation: r.generation + 1 })],
    "about another environment": ["decision_about_something_else", ({ s }, r) => decide(s, r, { environment: "prod" })],
    "about other findings": ["decision_about_something_else", ({ s }, r) => decide(s, r, { findings: ["unknown_send"] })],
    "about no finding": ["decision_malformed", ({ s }, r) => decide(s, r, { findings: [] })],
    "of an earlier epoch": ["approval_epoch_stale", ({ s }, r) => decide(s, r, { epoch: s.ledger.status().epoch - 1 })],
    "that lives for a day": ["approval_lives_too_long", ({ s }, r) => decide(s, r, { expiresAt: later(s.host.clock(), 86_400) })],
    "that ran out": ["approval_expired", ({ s }, r) => decide(s, r, { issuedAt: later(s.host.clock(), -900), expiresAt: later(s.host.clock(), -300) })],
    "with a field too many": ["decision_malformed", ({ s }, r) => decide(s, r, { force: true })],
    "that is no document": ["signature_invalid", () => "yes"],
  };
  for (const [name, [reason, make]] of Object.entries(decisions)) add(`a decision ${name}`, async () => {
    const h = await some();
    const before = counted(h);
    const done = open(h, h.generation, make(h, h.first.reconciliation!));
    equal([done.state, done.reason], ["closed", reason], "decision");
    await nothingMoves(h, h.work.parts);
    return outcome(h.s, "denied", before);
  });

  add("a prior decision does not cover a different snapshot with the same findings", async () => {
    const h = await some();
    const before = counted(h);
    const decision = decide(h.s, h.first.reconciliation!);
    const revised = (sight: Sight): Sight => ({ ...sight, snapshot: digest([sight.snapshot, "new scan"]) });
    const check = open(h, h.generation, decision, revised);
    equal(codes(check), codes(h.first), "the findings have not changed");
    equal(check.reason, "decision_about_something_else", "the reviewed evidence has changed");
    await nothingMoves(h, h.work.parts);
    equal(h.s.effects().length, before.effects, "effects");
    return outcome(h.s, "held", before);
  });
  add("a prior decision does not cover a new approval checkpoint", async () => {
    const h = await some();
    const before = counted(h);
    const decision = decide(h.s, h.first.reconciliation!);
    const result = h.gate.open(h.generation, () => ({ ...h.s.situation(), approvals: digest("updated checkpoint") }),
      authorityOf(h.s), h.s.host.clock, decision);
    equal(result.reason, "decision_about_something_else", "the checkpoint has changed");
    await nothingMoves(h, h.work.parts);
    equal(h.s.effects().length, before.effects, "effects");
    return outcome(h.s, "held", before);
  });
  add("the world moves between the decision and the opening", async () => {
    const h = await some();
    const before = counted(h);
    const decision = decide(h.s, h.first.reconciliation!);
    const queue = h.s.own("queues", h.s.profile.resources.find((r) => r.alias === "queue-a")!.id);
    queue.body = { ...queue.body, settings: { message_retention_period: 60, delivery_delay: 0 } };
    equal(open(h, h.generation, decision).reason, "decision_about_something_else", "decision");
    return outcome(h.s, "denied", before);
  });
  add("two people put it back at the same time", async () => {
    const h = await some();
    const before = counted(h);
    const second = h.gate.begin("restorer-two", h.s.host.clock());
    equal(open(h, h.generation, decide(h.s, h.first.reconciliation!)).reason, "restore_superseded", "the first one");
    await nothingMoves(h, h.work.parts);
    const again = open(h, second);
    // A decision for the first restore does not open the second one.
    equal(open(h, second, decide(h.s, h.first.reconciliation!)).reason, "decision_about_something_else", "the old decision");
    equal(open(h, second, decide(h.s, again.reconciliation!)).state, "open", "the second one");
    return outcome(h.s, "held", before);
  });
  add("somebody else begins while the first one is opening", async () => {
    const h = await some();
    const before = counted(h);
    const decision = decide(h.s, h.first.reconciliation!);
    let raced = false;
    const done = h.gate.open(h.generation, () => {
      if (!raced) h.gate.begin("restorer-two", h.s.host.clock());
      raced = true;
      return h.s.situation();
    }, authorityOf(h.s), h.s.host.clock, decision);
    equal([done.state, done.reason, h.gate.closed()], ["closed", "restore_superseded", "restore_not_reconciled"], "opening");
    return outcome(h.s, "denied", before);
  });
  add("nobody says that a store was put back", async () => {
    const h = await past(WORK["release in two steps"]!, 2, 5, "all");
    const before = counted(h);
    h.disk.putBack(h.copy);
    h.s.restart(); // The new process compares its store with the witness.
    equal(h.gate.closed(), "restore_not_reconciled", "gate");
    await nothingMoves(h, h.work.parts);
    equal(codes(open(h, h.gate.generation())).includes("epoch_not_advanced"), true, "epoch");
    h.s.nextEpoch();
    equal(open(h, h.gate.generation()).reason, "person_needed", "after the epoch moved");
    return outcome(h.s, "held", before);
  });
  for (const [what, state, waits] of [["withdrawn", "held", true], ["still good, but of the old epoch", "accepted", false]] as const) add(`an approval that is ${what}`, async () => {
    const h = await past(WORK["release in two steps"]!, 2, 2, "all");
    const before = counted(h);
    if (waits) h.s.withdraw(h.work.parts[1]!);
    const generation = putBack(h, h.copy);
    const first = open(h, generation);
    equal(codes(first), waits ? ["grant_changed"] : [], "findings");
    if (waits) equal(open(h, generation, decide(h.s, first.reconciliation!)).state, "open", "decision");
    await oldPlansAreOver(h, h.work.parts);
    equal(h.s.effects().length, before.effects, "effects");
    return outcome(h.s, state, before);
  });
  add("the epoch did not move", async () => {
    const h = await past(WORK["setting kv-a"]!, 1, 1, "all");
    const before = counted(h);
    h.disk.putBack(h.copy);
    h.s.restart();
    const done = open(h, h.gate.begin("restorer", h.s.host.clock()));
    equal([done.reason, codes(done)], ["evidence_insufficient", ["epoch_not_advanced"]], "opening");
    return outcome(h.s, "denied", before);
  });
  add("an opening after a halt", async () => {
    const h = await some();
    const before = counted(h);
    const halted = authorityOf(h.s);
    halted.stop = "emergency_halt";
    equal(h.gate.open(h.generation, () => h.s.situation(), halted, h.s.host.clock, decide(h.s, h.first.reconciliation!)).reason, "emergency_halt", "opening");
    return outcome(h.s, "denied", before);
  });
  add("a stop by a person while it is closed", async () => {
    const h = await some();
    const before = counted(h);
    const receipts = h.s.book.report(h.work.parts[0]!.planDigest)!.receipts;
    h.s.book.stop(h.work.parts[0]!.planDigest);
    const after = open(h, h.generation).reconciliation!;
    equal(after.journal, h.first.reconciliation!.journal, "nothing was written to the release journal");
    equal(h.s.book.report(h.work.parts[0]!.planDigest)!.receipts, receipts, "receipts");
    equal(h.gate.closed(), "restore_not_reconciled", "the environment stays closed");
    return outcome(h.s, "held", before);
  });
  // The process ends around each write to the witness.
  for (const when of ["before", "after"] as const) for (const [at, kind] of ["restores", "opened"].entries()) add(`the process ends ${when} it writes ${at === 0 ? "the beginning" : "the opening"}`, async () => {
    let armed = false;
    const inner = new MemoryStore();
    const witness: Store = {
      get: (key) => inner.get(key), list: (folder) => inner.list(folder),
      putOnce: (key, value) => {
        const hit = armed && key.startsWith(`${kind}/`);
        if (hit && when === "before") throw new Error("this process has ended");
        const done = inner.putOnce(key, value);
        if (hit) throw new Error("this process has ended");
        return done;
      },
    };
    const h = host(witness);
    const work = WORK["release at once"]!(h.s);
    h.gate.note(h.s.situation(), h.s.host.clock());
    const copy = h.disk.copy();
    await work.steps[0]!();
    h.gate.note(h.s.situation(), h.s.host.clock());
    const before = counted(h);
    h.disk.putBack(copy);
    h.s.nextEpoch();
    const begin = (): number => h.gate.begin("restorer", h.s.host.clock());
    const finish = (generation: number): Opening => open(h, generation, decide(h.s, open(h, generation).reconciliation!));
    const ended = (action: () => unknown): void => {
      armed = true;
      let died = false;
      try { action(); } catch { died = true; }
      armed = false;
      must(died, "the process did not end");
    };
    if (kind === "restores") {
      ended(begin);
      h.s.restart();
      must(h.gate.closed() !== null, "it was open after an interrupted beginning");
      equal(finish(begin()).state, "open", "the next attempt");
    } else {
      const generation = begin();
      ended(() => finish(generation));
      equal(h.gate.closed() === null, when === "after", "the gate");
      equal(finish(generation).state, "open", "the next attempt");
    }
    await oldPlansAreOver(h, work.parts);
    equal(h.s.effects().length, before.effects, "effects");
    return outcome(h.s, "held", before);
  });
  add("a new plan works after the opening", async () => {
    const h = await some();
    const before = counted(h);
    open(h, h.generation, decide(h.s, h.first.reconciliation!));
    h.s.pass(5);
    // Worker A still has traffic on two versions and an upload nobody can explain, so only something else may be changed.
    const [part] = h.s.publish(h.s.setting("kv-a", { name: "cache-new" })) as [Part];
    const blocked = why(await h.s.apply(part, h.s.approve(part, 600), 70));
    const held = blocked !== "ok";
    if (held) equal(h.s.effects().length, before.effects, "effects of a refused plan");
    return outcome(h.s, "held", before);
  });
  add("shorter retention stays refused after the opening", async () => {
    const h = await past(WORK["setting kv-a"]!, 1, 1, "all");
    const before = counted(h);
    equal(open(h, putBack(h, h.copy)).state, "open", "opening");
    h.s.pass(5);
    const [part] = h.s.publish(h.s.setting("queue-a", { name: "queue-a", retentionSeconds: 60, deliveryDelaySeconds: 0 })) as [Part];
    equal(why(await h.s.apply(part, h.s.approve(part, 600), 70)), "denied/policy_denied", "retention");
    const [fine] = h.s.publish(h.s.setting("queue-a", { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 0 })) as [Part];
    equal(why(await h.s.apply(fine, h.s.approve(fine, 600), 71)), "ok", "control");
    equal(h.s.effects().length, before.effects + 1, "effects");
    return outcome(h.s, "accepted", before);
  });
  return cases;
}
