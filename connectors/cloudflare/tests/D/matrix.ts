// Large sets of failures through the whole connector: Session A's `invoke`, Session B's policy and ledger, this session's
// tools and Session F's simulated provider. Every case has a world of its own. integration: mock
//
//   node connectors/cloudflare/tests/D/matrix.ts     runs all of them and prints the counts, with the provider calls
import { OPERATIONS } from "../../index.ts";
import type { Result } from "../../index.ts";
import { digest } from "../../plans/core.ts";
import type { JsonObject } from "../../plans/core.ts";
import type { Part } from "../../release/connector.ts";
import { sign } from "../B/world.ts";
import type { Signer } from "../B/world.ts";
import { restores } from "./restore-cases.ts";
import { stack, why } from "./stack.ts";
import type { Alias, Options, Stack } from "./stack.ts";

export interface Outcome {
  readonly end: string;
  readonly reads: number;
  readonly commands: number;
  readonly effects: number;
  /** How long the part took that the case is about, if that is not the whole case. */
  readonly ms?: number;
}
export interface Case {
  readonly id: string;
  /** Runs the case and throws at the first thing that is not as it has to be. */
  readonly run: () => Promise<Outcome>;
}

const UPLOAD = "release.post.versions";
const MOVE = "release.post.deployments";
const DATA_PLAN = digest("data plan");
const OLDER = { source_sha: "a".repeat(40), manifest_digest: digest("older release") };
const WORKERS = ["worker-a", "worker-b"] as const;

function must(right: boolean, what: string): asserts right {
  if (!right) throw new Error(what);
}
const equal = (seen: unknown, wanted: unknown, what: string): void => must(JSON.stringify(seen) === JSON.stringify(wanted), `${what}: ${JSON.stringify(seen)} is not ${JSON.stringify(wanted)}`);
const isCommand = (id: string): boolean => OPERATIONS.get(id)!.mutates;
const outcome = (s: Stack, end: string): Outcome => {
  s.ledger.journal.verify("demo-gefi");
  const commands = s.calls.filter(isCommand).length;
  return { end, reads: s.calls.length - commands, commands, effects: s.effects().length };
};
const gone = (r: Result): boolean => r.status === "ok" || r.status === "partial";
const shares = (s: Stack, worker: (typeof WORKERS)[number]): number[] => s.serves(worker).map((item) => item.percentage);

// Releases -----------------------------------------------------------------------------------------------------------

const TRAFFIC: readonly (readonly number[])[] = [[100], [10, 100], [50, 100], [5, 25, 100], [1, 10, 50, 100]];
const VALUES: readonly (readonly [Alias, JsonObject])[] = [
  ["queue-a", { name: "queue-a", retentionSeconds: 604_800, deliveryDelaySeconds: 5 }],
  ["kv-a", { name: "cache-b" }],
  ["dns-www", { type: "CNAME", name: "www.zone-a.example", content: "worker-a.example", ttl: 120, proxied: true }],
  ["route-a", { pattern: "zone-a.example/v2/*", worker: "worker-a" }],
  ["worker-a", { observability: true, logpush: true }],
];

/** Carries out a release of both Workers, one call for each traffic step. `each` runs before every call. */
async function release(s: Stack, traffic: readonly number[], each: () => void = () => undefined): Promise<Part[]> {
  const parts = [...s.publish(s.releaseOf(traffic))];
  const approvals = parts.map((part) => s.approve(part, 3600));
  let attempt = 0;
  for (const [index, part] of parts.entries()) {
    for (const percent of traffic) {
      each();
      const done = await s.deploy(part, approvals[index]!, ++attempt);
      must(gone(done), `${part.ref} at ${percent}: ${why(done)}`);
      equal(shares(s, WORKERS[index]!), percent === 100 ? [100] : [percent, 100 - percent], "traffic");
      each();
      equal(await s.healthy(part), "match", "health");
    }
  }
  return parts;
}
const inOrder = (traffic: readonly number[]): string[] => WORKERS.flatMap(() => [UPLOAD, ...traffic.map(() => MOVE)]);

function releases(): Case[] {
  const cases: Case[] = [];
  const whole = (id: string, traffic: readonly number[], options: Options, each?: (s: Stack) => void): void => {
    cases.push({ id: `release ${traffic.join("-")} ${id}`, run: async () => {
      const s = stack(options);
      const parts = await release(s, traffic, () => each?.(s));
      equal(s.effects(), inOrder(traffic), "effects");
      equal(s.book.report(parts[0]!.planDigest)!.state, "verified", "state");
      must(parts.every((part) => s.book.evidence(part.planDigest)!["complete"] === true), "evidence");
      return outcome(s, "verified");
    } });
  };
  for (const traffic of TRAFFIC) {
    whole("undisturbed", traffic, {});
    whole("new process for every call", traffic, {}, (s) => s.restart());
    whole("with a soak between the calls", traffic, {}, (s) => s.pass(120));
    // The answer to a deployment is lost. Reading settles it, and nothing is sent twice.
    for (let lost = 1; lost <= traffic.length * 2; lost++) whole(`lost answer to deployment ${lost}`, traffic, { faults: [{ kind: "lost_acknowledgement", operation: MOVE, from: lost }] });
  }
  // The provider refuses a command. The release ends there, and nothing of it is unknown.
  for (const [operation, from] of [[UPLOAD, 1], [MOVE, 1], [MOVE, 2]] as const) {
    cases.push({ id: `release 10-100 refused ${operation} ${from}`, run: async () => {
      const s = stack({ faults: [{ kind: "rate_limited", operation, from }] });
      const parts = s.publish(s.releaseOf([10, 100])) as [Part, Part];
      const [first] = parts.map((part) => s.approve(part));
      let done = await s.deploy(parts[0], first!, 1);
      if (from === 2) {
        must(gone(done), why(done));
        await s.healthy(parts[0]);
        done = await s.deploy(parts[0], first!, 2);
      }
      must(!gone(done), "a refused command was reported as done");
      equal(s.book.report(parts[0].planDigest)!.unresolved, [], "unresolved");
      const sent = s.effects().length;
      must(!gone(await s.deploy(parts[0], first!, 3)), "the release went on");
      equal(s.effects().length, sent, "effects after the end");
      return outcome(s, why(done));
    } });
  }
  for (const [alias, desired] of VALUES) {
    const single = (id: string, faults: Options["faults"], check: (s: Stack, part: Part, done: Result) => Promise<string>): void => {
      cases.push({ id: `setting ${alias} ${id}`, run: async () => {
        const s = stack({ faults: faults ?? [] });
        const [part] = s.publish(s.setting(alias, desired)) as [Part];
        const done = await s.apply(part, s.approve(part));
        return outcome(s, await check(s, part, done));
      } });
    };
    single("undisturbed and repeated", [], async (s, part, done) => {
      must(gone(done), why(done));
      if (alias === "dns-www") s.pass(301);
      equal(await s.book.settle(part.planDigest), "match", "settled");
      const again = await s.apply(part, "approval-1");
      must(gone(again), "the stored answer is gone");
      equal(s.effects().length, 1, "effects");
      return "verified";
    });
    const operation = { "queue-a": "storage_change.patch.queues", "kv-a": "storage_change.put.kv", "dns-www": "edge_change.patch.dns", "route-a": "release.put.routes", "worker-a": "release.patch.script_settings", "worker-b": "" }[alias];
    single("refused by the provider", [{ kind: "rate_limited", operation }], async (s, part, done) => {
      must(!gone(done), "a refused command was reported as done");
      equal([s.effects().length, s.book.report(part.planDigest)!.unresolved.length], [0, 0], "effects and open questions");
      return why(done);
    });
    single("server error", [{ kind: "server_error", operation, times: 9 }], async (s, _part, done) => {
      equal([why(done), s.effects().length, s.calls.filter(isCommand).length], ["unknown_effect/mutation_outcome_unknown", 0, 1], "answer, effects and commands");
      return why(done);
    });
  }
  return cases;
}

// Recovery -----------------------------------------------------------------------------------------------------------

const back = (s: Stack, worker: (typeof WORKERS)[number], version: string) => s.wanted([{ ref: s.refs[worker], kind: "worker", action: "rollback", desired: { worker, version } }]);

/** Runs a release until the answer to health question `bad` is wrong. Returns the last part. */
async function broken(s: Stack, traffic: readonly number[], bad: number): Promise<{ part: Part; worker: (typeof WORKERS)[number]; parts: readonly Part[] }> {
  const parts = s.publish(s.releaseOf(traffic));
  const approvals = parts.map((part) => s.approve(part, 3600));
  for (let step = 0; ; step++) {
    const index = Math.floor(step / traffic.length);
    const part = parts[index]!;
    const done = await s.deploy(part, approvals[index]!, step + 1);
    must(gone(done), why(done));
    if (step < bad) equal(await s.healthy(part), "match", "health");
    else {
      equal(await s.book.confirm(part.planDigest, { ok: false }), "readback_not_ok", "health");
      return { part, worker: WORKERS[index]!, parts };
    }
  }
}

function recoveries(): Case[] {
  const cases: Case[] = [];
  for (const traffic of TRAFFIC.slice(0, 4)) {
    // The last step too: the ledger has closed that release, and it still can be named as the one to repair.
    for (let bad = 0; bad < traffic.length * 2; bad++) {
      for (const how of ["at once", "in a new process", "with a lost answer"] as const) {
        cases.push({ id: `rollback ${traffic.join("-")} after step ${bad} ${how}`, run: async () => {
          const s = stack(how === "with a lost answer" ? { faults: [{ kind: "lost_acknowledgement", operation: MOVE, from: bad + 2 }] } : {});
          const old = { "worker-a": s.old("worker-a"), "worker-b": s.old("worker-b") };
          for (const version of Object.values(old)) s.book.trust(version, OLDER);
          const { part, worker } = await broken(s, traffic, bad);
          if (how === "in a new process") { s.restart(); s.pass(60); }
          const sent = s.effects().length;
          const [repair] = s.publish(back(s, worker, old[worker]), s.book.report(part.planDigest)!.job, DATA_PLAN) as [Part];
          const done = await s.rollback(repair, old[worker], s.approve(repair));
          must(gone(done), why(done));
          equal([s.effects().length - sent, shares(s, worker), s.old(worker)], [1, [100], old[worker]], "what serves");
          equal(await s.book.confirm(repair.planDigest, { ok: true, release: OLDER }), "match", "health of the old version");
          equal([s.book.report(repair.planDigest)!.state, s.book.report(part.planDigest)!.reason], ["verified", "recovered"], "states");
          // The environment is free again.
          const [next] = s.publish(s.setting("kv-a", { name: "cache-b" })) as [Part];
          const after = await s.apply(next, s.approve(next));
          must(gone(after), why(after));
          return outcome(s, "recovered");
        } });
      }
    }
  }
  // Rollbacks that must not happen, or that do not bring the old version back.
  const refused = (id: string, prepare: (s: Stack, old: string, part: Part) => Promise<Part> | Part, wanted: (s: Stack, done: Result, repair: Part) => Promise<void> | void): void => {
    cases.push({ id: `rollback refused: ${id}`, run: async () => {
      const s = stack();
      const old = s.old("worker-a");
      s.book.trust(old, OLDER);
      const { part } = await broken(s, [10, 100], 0);
      const repair = await prepare(s, old, part);
      const sent = s.effects().length;
      const done = await s.rollback(repair, String(s.book.document(repair.planDigest)!["version_ref"]), s.approve(repair));
      equal(s.effects().length, sent, "effects");
      await wanted(s, done, repair);
      return outcome(s, "refused");
    } });
  };
  const only = (parts: readonly Part[]): Part => parts[0]!;
  const blocked = (code: string) => async (s: Stack, done: Result, repair: Part): Promise<void> => {
    must(!gone(done), "it was allowed");
    const { blockers } = ((await s.call("cf_validate", { planDigest: repair.planDigest })) as { data: { blockers: string[] } }).data;
    must(blockers.includes(code), `${JSON.stringify(blockers)} has no ${code}`);
  };
  const denied = (_: Stack, done: Result): void => must(!gone(done), "it was allowed");
  refused("no plan for the data", (s, old, part) => only(s.publish(back(s, "worker-a", old), s.book.report(part.planDigest)!.job)), blocked("data_recovery_plan_missing"));
  refused("a version that nobody found healthy", (s, _, part) => only(s.publish(back(s, "worker-a", s.inventory.versions(s.refs["worker-a"])[2]!.version), s.book.report(part.planDigest)!.job, DATA_PLAN)), blocked("rollback_version_never_verified"));
  refused("the failed release is not named", (s, old) => only(s.publish(back(s, "worker-a", old), null, DATA_PLAN)), denied);
  refused("another release is named", (s, old) => only(s.publish(back(s, "worker-a", old), digest("other"), DATA_PLAN)), denied);
  refused("only the other Worker is repaired", (s, _, part) => {
    s.book.trust(s.inventory.versions(s.refs["worker-b"])[1]!.version, OLDER);
    return only(s.publish(back(s, "worker-b", s.inventory.versions(s.refs["worker-b"])[1]!.version), s.book.report(part.planDigest)!.job, DATA_PLAN));
  }, denied);
  cases.push({ id: "a rollback whose version answers wrongly is not a recovery", run: async () => {
    const s = stack();
    const old = s.old("worker-a");
    s.book.trust(old, OLDER);
    const { part } = await broken(s, [10, 100], 0);
    const [repair] = s.publish(back(s, "worker-a", old), s.book.report(part.planDigest)!.job, DATA_PLAN) as [Part];
    must(gone(await s.rollback(repair, old, s.approve(repair))), "the rollback");
    equal(await s.healthy(repair), "version_mismatch", "health");
    equal([s.book.report(repair.planDigest)!.state, s.book.report(part.planDigest)!.reason], ["failed", "recovery_failed"], "states");
    const [next] = s.publish(s.setting("kv-a", { name: "cache-b" })) as [Part];
    must(!gone(await s.apply(next, s.approve(next))), "the environment was given away");
    return outcome(s, "still_broken");
  } });
  return cases;
}

// Authority ----------------------------------------------------------------------------------------------------------

interface Ready {
  readonly s: Stack;
  readonly part: Part;
  readonly call: (approval: string, attempt?: number, more?: object) => Promise<Result>;
}
/** One valid call of each kind, ready to be sent. */
const TARGETS: Readonly<Record<string, () => Ready>> = {
  ...Object.fromEntries(VALUES.map(([alias, desired]) => [`apply ${alias}`, () => {
    const s = stack();
    const [part] = s.publish(s.setting(alias, desired)) as [Part];
    return { s, part, call: (approval: string, attempt = 1, more = {}) => s.apply(part, approval, attempt, more) };
  }])),
  "deploy worker-a": () => {
    const s = stack();
    const [part, other] = s.publish(s.releaseOf([10, 100])) as [Part, Part];
    s.approve(other);
    return { s, part, call: (approval, attempt = 1, more = {}) => s.deploy(part, approval, attempt, more) };
  },
  "rollback worker-a": () => {
    const s = stack();
    const { version } = s.inventory.versions(s.refs["worker-a"])[1]!;
    s.book.trust(version, OLDER);
    const [part] = s.publish(back(s, "worker-a", version), null, DATA_PLAN) as [Part];
    return { s, part, call: (approval, attempt = 1, more = {}) => s.rollback(part, version, approval, attempt, more) };
  },
};

type Attack = (ready: Ready) => Promise<Result>;
const altered = (edit: (plan: JsonObject, s: Stack) => object): Attack => ({ s, part, call }) => call(s.approve(part, 900, edit(s.book.document(part.planDigest)!, s)));
const signedBy = (signer: Signer): Attack => ({ s, part, call }) => call(s.approve(part, 900, {}, signer));
const later = (happens: (ready: Ready) => void): Attack => (ready) => {
  const approval = ready.s.approve(ready.part);
  happens(ready);
  return ready.call(approval);
};
const asked = (more: object): Attack => ({ s, part, call }) => call(s.approve(part), 1, more);
const swapped = (edit: (plan: any) => void): Attack => ({ s, part, call }) => {
  const document = structuredClone(s.book.document(part.planDigest)!);
  edit(document);
  s.swap(part.planDigest, document);
  return call(s.approve(part));
};
const withdrawn = (s: Stack, node: string, identity: string): void => s.ledger.withdraw(sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node, identity }));

const ATTACKS: Readonly<Record<string, Attack>> = {
  "approval for another agent": altered(() => ({ principal: { kind: "agent", id: "demo-gefi-auditor" } })),
  "approval for a person": altered(() => ({ principal: { kind: "human", id: "demo-gefi-agent" } })),
  "approval for another task": altered(() => ({ task: "task-two" })),
  "approval for another project": altered(() => ({ project: "demo-two" })),
  "approval for prod": altered(() => ({ environment: "prod" })),
  "approval for another profile": altered(() => ({ profile_digest: digest("other") })),
  "approval for another operation": altered((plan) => ({ operation: plan["operation"] === "deploy" ? "retire" : "deploy" })),
  "approval for another resource": altered(() => ({ resource_key: digest("other") })),
  "approval for another state": altered(() => ({ expected_state_digest: digest("other") })),
  "approval for another plan": altered(() => ({ plan_digest: digest("other") })),
  "approval for another artifact": altered(() => ({ artifact_digest: digest("other") })),
  "approval for less money": altered(() => ({ max_cost_microusd: 999 })),
  "approval of an older epoch": altered((_, s) => ({ policy_epoch: s.ledger.status().epoch - 1 })),
  "approval of a later epoch": altered((_, s) => ({ policy_epoch: s.ledger.status().epoch + 1 })),
  "approval from the future": altered(() => ({ issued_at: "2026-01-01T00:30:00Z", expires_at: "2026-01-01T00:40:00Z" })),
  "approval from the past": altered(() => ({ issued_at: "2025-12-31T00:00:00Z", expires_at: "2025-12-31T00:30:00Z" })),
  "approval with a field too many": altered(() => ({ note: "please" })),
  "approval signed with an unknown key": signedBy("stranger"),
  "approval signed by the issuer": signedBy("issuer"),
  "approval signed by the operator": signedBy("operator"),
  "approval signed by a reviewer of nothing": signedBy("reviewer-two"),
  "approval withdrawn": later(({ s, part }) => s.withdraw(part)),
  "approval run out": later(({ s }) => s.pass(901)),
  "agent withdrawn": later(({ s }) => withdrawn(s, "principal", "demo-gefi-agent")),
  "reviewer withdrawn": later(({ s }) => withdrawn(s, "principal", "reviewer-one")),
  "halt": later(({ s }) => { s.keep(); s.ledger.engageHalt(); }),
  "halt that is over": later(({ s }) => { s.ledger.engageHalt(); s.ledger.releaseHalt(sign("operator", { contract: "gefi.cloudflare.halt-release.v1", halt_seq: s.ledger.status().halt_seq })); }),
  "session of before a halt": later(({ s }) => { s.keep(); s.ledger.engageHalt(); s.ledger.releaseHalt(sign("operator", { contract: "gefi.cloudflare.halt-release.v1", halt_seq: s.ledger.status().halt_seq })); }),
  "session run out": later(({ s }) => { s.keep(); s.pass(3601); }),
  "caller is another agent": later(({ s }) => s.become("demo-gefi-auditor")),
  "caller works on another task": later(({ s }) => s.become("demo-gefi-agent", "task-two")),
  "plan stopped by a person": async ({ s, part, call }) => {
    const approval = s.approve(part);
    s.book.stop(part.planDigest);
    return call(approval);
  },
  "no approval": ({ call }) => call("approval-none"),
  "approval not named": ({ call }) => call("approval-none", 1, { approvalRef: undefined }),
  "another plan is named": asked({ planDigest: digest("other") }),
  "another project is named": asked({ profile: "demo-two" }),
  "prod is named": asked({ env: "prod" }),
  "a field too many": asked({ force: true }),
  "no idempotency key": asked({ idempotencyKey: undefined }),
  "another tool": ({ s, part }) => {
    const input = { planDigest: part.planDigest, approvalRef: s.approve(part), idempotencyKey: "key-000000000000001" };
    return part.bundleDigest === null ? s.call("cf_deploy", { ...input, bundleDigest: digest("x") }) : s.call("cf_apply", input);
  },
  "document with another body": swapped((plan) => { plan.steps[0].body_digest = digest("other"); }),
  "document with another state": swapped((plan) => { plan.base_state_digest = plan.steps[0].state_digest = digest("other"); }),
  "document with another resource": swapped((plan) => { plan.resource_key = plan.release.resource_keys[0] = digest("other"); }),
  "document without a price": swapped((plan) => { plan.max_cost_microusd = plan.steps[0].max_cost_microusd = 0; }),
  "document with a step twice": swapped((plan) => { plan.steps.push(plan.steps.at(-1)); }),
  "document of the older contract": swapped((plan) => { for (const key of ["steps", "release", "recovers", "version_ref"]) delete plan[key]; plan.contract = "gefi.cloudflare.plan.v1"; }),
};

/** Something ends the authority of a release after `done` steps, and the next step must not be sent. */
const ENDINGS: Readonly<Record<string, (s: Stack, parts: readonly Part[]) => void | Promise<unknown>>> = {
  "approval withdrawn": (s, parts) => s.withdraw(parts[0]!),
  "approval of the other Worker withdrawn": (s, parts) => s.withdraw(parts[1]!),
  "approval run out": (s) => s.pass(3601),
  "halt": (s) => { s.keep(); s.ledger.engageHalt(); },
  "agent withdrawn": (s) => withdrawn(s, "principal", "demo-gefi-agent"),
  "stopped by a person": (s, parts) => s.job(parts[1]!.jobRef, "stop"),
  "caller is another agent": (s) => s.become("demo-gefi-auditor"),
  "traffic moved by somebody else": (s) => {
    const list = s.collections.get("deployments")!;
    for (const worker of WORKERS) {
      const now = list.findLast((r) => r.account === s.place.accountId && r.parent === worker)!;
      const [version] = now.body["versions"] as [JsonObject];
      const other = s.collections.get("versions")!.find((r) => r.account === s.place.accountId && r.parent === worker && r.id !== version["version_id"])!;
      list.push({ ...now, id: `other-${worker}`, body: { ...now.body, id: `other-${worker}`, created_on: new Date(s.provider.now() + 1000).toISOString(), versions: [{ version_id: other.id, percentage: 100 }] } });
    }
  },
};

function negatives(): Case[] {
  const cases: Case[] = [];
  for (const [target, make] of Object.entries(TARGETS)) {
    for (const [attack, run] of Object.entries(ATTACKS)) {
      cases.push({ id: `${target}: ${attack}`, run: async () => {
        const ready = make();
        // A host that is asked by nobody gives no session. That is a refusal too.
        const done = await run(ready).then(why, (error: { code?: string }) => {
          must(error.code !== undefined, String(error));
          return `no_session/${error.code}`;
        });
        must(!["ok", "partial"].includes(done), "it was allowed");
        equal([ready.s.calls.filter(isCommand), ready.s.effects()], [[], []], "commands and effects");
        return outcome(ready.s, done);
      } });
    }
  }
  const traffic = [10, 100];
  for (const [ending, end] of Object.entries(ENDINGS)) {
    for (let done = 1; done < traffic.length * 2; done++) {
      cases.push({ id: `release after step ${done}: ${ending}`, run: async () => {
        const s = stack();
        const parts = s.publish(s.releaseOf(traffic));
        const approvals = parts.map((part) => s.approve(part, 3600));
        for (let step = 0; step < done; step++) {
          const index = Math.floor(step / traffic.length);
          const answer = await s.deploy(parts[index]!, approvals[index]!, step + 1);
          must(gone(answer), why(answer));
          equal(await s.healthy(parts[index]!), "match", "health");
        }
        const sent = s.calls.filter(isCommand).length;
        await end(s, parts);
        const index = Math.floor(done / traffic.length);
        const answer = await s.deploy(parts[index]!, approvals[index]!, 9).then(why, (error: { code?: string }) => {
          must(error.code !== undefined, String(error));
          return `no_session/${error.code}`;
        });
        must(!["ok", "partial"].includes(answer), "it was allowed");
        equal(s.calls.filter(isCommand).length, sent, "commands");
        return outcome(s, answer);
      } });
    }
  }
  return cases;
}
/** The same calls without an attack work. Otherwise the refusals above would show nothing. */
export const CONTROLS: readonly Case[] = Object.entries(TARGETS).map(([target, make]) => ({ id: `${target}: allowed`, run: async () => {
  const { s, part, call } = make();
  const done = await call(s.approve(part));
  must(gone(done), why(done));
  must(s.effects().length > 0, "nothing was sent");
  return outcome(s, "allowed");
} }));

// Interruptions ------------------------------------------------------------------------------------------------------

/** What a call looks like when its process ends at moment `at`, and what the next process makes of it. */
function interrupted(id: string, start: (s: Stack) => { first: () => Promise<unknown>; again: (attempt: number) => Promise<Result>; part: Part; allowed: readonly string[]; finished: () => boolean }, prefix: number, at: number): Case {
  return { id: `${id}, ended at moment ${at}`, run: async () => {
    const s = stack({ diesAt: prefix + at });
    const { first, again, part, allowed, finished } = start(s);
    await first().catch(() => undefined);
    must(s.died(), "the process did not end");
    s.restart();
    s.pass(200); // The lease of the dead process and the time for late effects are over.
    s.ledger.recover();
    let last = "";
    for (let attempt = 2; attempt < 5; attempt++) {
      last = why(await again(attempt));
      const report = s.book.report(part.planDigest);
      if (report?.waiting === "health_awaited" || report?.reason === "health_awaited") await s.healthy(part);
    }
    // Never more than what one undisturbed run does, in its order.
    const effects = s.effects();
    equal(effects, allowed.slice(0, effects.length), "effects");
    const complete = s.book.evidence(part.planDigest)?.["complete"] === true;
    if (complete) must(finished(), "called complete, and it is not there");
    if (complete) return outcome(s, "finished_later");
    // It stays open. Nobody else gets the environment on the quiet while something of it may be in effect.
    if (effects.length > 0) {
      const [next] = s.publish(s.setting("kv-a", { name: "cache-z" })) as [Part];
      must(!gone(await s.apply(next, s.approve(next))), "the environment was given away");
    }
    return outcome(s, finished() ? "in_effect_but_open" : effects.length > 0 ? `held: ${last}` : `nothing_sent: ${last}`);
  } };
}
async function interruptions(): Promise<Case[]> {
  const cases: Case[] = [];
  const add = async (id: string, start: Parameters<typeof interrupted>[1]): Promise<void> => {
    const probe = stack();
    const { first } = start(probe);
    const prefix = probe.moments();
    await first();
    const count = probe.moments() - prefix;
    for (let at = 1; at <= count; at++) cases.push(interrupted(id, start, prefix, at));
  };
  for (const [alias, desired] of VALUES) {
    await add(`setting ${alias}`, (s) => {
      const [part] = s.publish(s.setting(alias, desired)) as [Part];
      const approval = s.approve(part, 3600);
      const before = JSON.stringify(s.stateOf(alias, {}));
      const again = (attempt: number) => s.apply(part, approval, attempt);
      return { part, first: () => again(1), again, allowed: [{ "queue-a": "storage_change.patch.queues", "kv-a": "storage_change.put.kv", "dns-www": "edge_change.patch.dns", "route-a": "release.put.routes", "worker-a": "release.patch.script_settings", "worker-b": "" }[alias]], finished: () => JSON.stringify(s.stateOf(alias, {})) !== before };
    });
  }
  await add("first Worker of a release", (s) => {
    const [part, other] = s.publish(s.releaseOf([10, 100])) as [Part, Part];
    s.approve(other, 3600);
    const approval = s.approve(part, 3600);
    const old = s.old("worker-a");
    const again = (attempt: number) => s.deploy(part, approval, attempt);
    return { part, first: () => again(1), again, allowed: [UPLOAD, MOVE, MOVE], finished: () => s.old("worker-a") !== old && shares(s, "worker-a")[0] === 100 };
  });
  await add("rollback", (s) => {
    const { version } = s.inventory.versions(s.refs["worker-a"])[1]!;
    s.book.trust(version, s.world.release);
    const [part] = s.publish(back(s, "worker-a", version), null, DATA_PLAN) as [Part];
    const approval = s.approve(part, 3600);
    const again = (attempt: number) => s.rollback(part, version, approval, attempt);
    return { part, first: () => again(1), again, allowed: [MOVE], finished: () => s.old("worker-a") === version };
  });
  return cases;
}

export const GROUPS: Readonly<Record<string, { readonly required: number; readonly cases: () => readonly Case[] | Promise<readonly Case[]> }>> = {
  release: { required: 50, cases: releases },
  recovery: { required: 30, cases: recoveries },
  authorization: { required: 300, cases: negatives },
  interruption: { required: 100, cases: interruptions },
  restore: { required: 100, cases: restores },
};

/** `part` of `parts` takes every nth case, so that a large group can run in several processes. */
export async function runGroup(name: string, part = 0, parts = 1) {
  const { required, cases } = GROUPS[name]!;
  const all = (await cases()).filter((_, index) => index % parts === part);
  const failed: { id: string; error: string }[] = [];
  const ends: Record<string, number> = {};
  const total = { reads: 0, commands: 0, effects: 0 };
  const times: number[] = [];
  for (const { id, run } of all) {
    try {
      const began = performance.now();
      const done = await run();
      times.push(done.ms ?? performance.now() - began);
      ends[done.end] = (ends[done.end] ?? 0) + 1;
      for (const key of ["reads", "commands", "effects"] as const) total[key] += done[key];
    } catch (error) {
      failed.push({ id, error: error instanceof Error ? error.message : String(error) });
    }
  }
  return { group: name, integration: "mock", required, run: all.length, distinct: new Set(all.map((item) => item.id)).size, passed: all.length - failed.length, providerCalls: total, p95Ms: Math.round((times.sort((a, b) => a - b)[Math.ceil(times.length * 0.95) - 1] ?? 0) * 10) / 10, ends, failed };
}

if (import.meta.main ?? process.argv[1] === import.meta.filename) {
  const only = process.argv.slice(2);
  for (const name of only.length > 0 ? only : Object.keys(GROUPS)) {
    const result = await runGroup(name);
    process.stdout.write(`${JSON.stringify(result, null, 1)}\n`);
    if (result.failed.length > 0 || result.distinct < result.required || result.distinct !== result.run) process.exitCode = 1;
  }
}
