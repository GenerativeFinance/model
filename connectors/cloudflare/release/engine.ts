// Carries one approved plan through the states. It writes a receipt before each command and never repeats a command.
import { digest, later, Refusal, same } from "../plans/core.ts";
import type { Json, JsonObject } from "../plans/core.ts";
import { intact, stateDigest } from "../plans/plan.ts";
import type { ChangePlan, PlannedChange } from "../plans/plan.ts";
import { readBinding, rollbackDigest, validatePlan } from "../plans/validate.ts";
import type { HostPolicy, Preflight } from "../plans/validate.ts";
import { appliedNames } from "../changes/state/migrations.ts";
import { predict } from "../changes/state/resources.ts";
import { propagationSeconds } from "../changes/protected/edge.ts";
import { checkApproval, liveProblem } from "./approval.ts";
import type { Approval, Authority } from "./approval.ts";
import type { Entry, Journal, Receipt, State } from "./journal.ts";
import { checkReadback, identityOf } from "./manifest.ts";
import type { Identity } from "./manifest.ts";
import { NotAsked, Rejected } from "./provider.ts";
import type { Fence } from "./restore.ts";
import type { Answered, Ask, Command, LiveProvider, Provider, Step } from "./provider.ts";

export interface Budget {
  /** Null when the amount is set aside for this job, otherwise the reason. Asking twice for one job reserves once. */
  reserve(job: string, microusd: number, now: string): string | null;
}

export interface Ports {
  readonly provider: Provider;
  readonly journal: Journal;
  readonly authority: Authority;
  readonly budget: Budget;
  readonly clock: () => string;
  readonly policy: HostPolicy;
  readonly preflights: readonly Preflight[];
  /** What a new version must answer on `/health`. Null when the plan deploys nothing. */
  readonly release: Identity | null;
  /** What each known good version answered when it was read back. */
  readonly knownGood: ReadonlyMap<string, Identity>;
  /** For a host whose store can be put back from a backup. */
  readonly fence?: Fence | undefined;
}

export interface Report {
  readonly integration: "simulated";
  readonly qualifies: false;
  readonly job: string;
  readonly state: State;
  readonly reason: string;
  /** Why the job waits, when it has not ended. */
  readonly waiting: string | null;
  /** While it waits for approvals: the resources that have none. */
  readonly missing: readonly string[];
  readonly landed: readonly { readonly change: string; readonly step: string; readonly confirmed: boolean; readonly observedDigest?: string }[];
  /** Commands whose effect nobody could establish. A person must look before anything else happens. */
  readonly unresolved: readonly string[];
  readonly claims: { readonly dataRestored: false; readonly secretValueVerified: false; readonly live: false };
  readonly receipts: number;
  readonly head: string;
}

type Held = Pick<Approval, "target" | "approvalId" | "epoch" | "expiresAt" | "recovers">;
const FINAL: readonly State[] = ["verified", "failed", "halted", "recovering"];
const RECOVERABLE: readonly State[] = ["failed", "halted", "unknown_effect"];
const MAX_REFUSALS = 100;

export function stepsOf(plan: ChangePlan): readonly Step[] {
  return plan.changes.flatMap((change): Step[] => {
    if (change.kind === "worker" && change.action === "rollback") return [{ change: change.ref, kind: "rollback" }];
    if (change.kind !== "worker" || change.action !== "deploy") return [{ change: change.ref, kind: "apply" }];
    const shares = (change.desired as { traffic: number[] }).traffic;
    return [{ change: change.ref, kind: "upload" }, ...shares.map((percent) => ({ change: change.ref, kind: "traffic" as const, percent }))];
  });
}

const label = (step: Step): string => (step.kind === "traffic" ? `traffic_${step.percent}` : step.kind);

/** Runs until the job ends or has to wait. Calling it again continues from the receipts, also in a new process. */
export function runJob(plan: ChangePlan, envelopes: readonly unknown[], ports: Ports, may: May = () => null): Report {
  const { provider } = ports;
  const work = start(plan, envelopes, ports, may);
  let next = work.next();
  while (next.done !== true) {
    const ask = next.value;
    let answer: unknown;
    try {
      answer = ask.kind === "send" ? provider.send(ask.command) : ask.kind === "health" ? provider.health(ask.ref, ask.version) : undefined;
    } catch (error) {
      next = work.throw(error);
      continue;
    }
    next = work.next(answer);
  }
  return next.value;
}

/** Says why this call must not send a step, or null. The job then waits, and a later call goes on from there. */
export type May = (step: Step) => string | null;

/** The same engine for a provider that answers later. */
export async function runLive(plan: ChangePlan, envelopes: readonly unknown[], ports: Omit<Ports, "provider"> & { readonly provider: LiveProvider }, may: May): Promise<Report> {
  const { provider } = ports;
  const work = start(plan, envelopes, ports, may);
  let next = work.next();
  while (next.done !== true) {
    const ask = next.value;
    let answer: unknown;
    try {
      answer = ask.kind === "send" ? await provider.send(ask.command) : ask.kind === "health" ? await provider.health(ask.ref, ask.version) : await provider.refresh(ask.ref);
    } catch (error) {
      next = work.throw(error);
      continue;
    }
    next = work.next(answer);
  }
  return next.value;
}

type Reading = Omit<Ports, "provider"> & { readonly provider: Pick<Provider, "simulated" | "observe" | "named" | "versions" | "uploaded" | "madeByUs"> };
type Work<T> = Generator<Ask, T, unknown>;

function start(plan: ChangePlan, envelopes: readonly unknown[], ports: Reading, may: May): Work<Report> {
  intact(plan);
  if (ports.provider.simulated !== true) throw new Refusal("live_provider_refused", "only a simulated provider may be used");
  enter(ports);
  return new Job(plan, envelopes, ports, may).run();
}

/** A store that was put back is not written to before somebody compared it with the world. */
function enter({ fence }: Reading): void {
  const closed = fence?.closed() ?? null;
  if (closed !== null) throw new Refusal(closed, "the store was put back, and nobody has compared it yet");
}

/** What is on record about a job. It asks nobody and writes nothing. Null when the job has not begun. */
export function readJob(plan: ChangePlan, ports: Reading): Report | null {
  const job = new Job(intact(plan), [], ports, () => null);
  return job.receipts.length === 0 ? null : job.report(null);
}

/** One job at a time holds this. */
export const scopeOf = (plan: ChangePlan): string => `${plan.project} ${plan.environment} ${plan.account}`;

/** Ends a job before its next command. What was already sent cannot be called back; false means that such a command is still open. */
export function haltJob(plan: ChangePlan, ports: Reading, reason: string): boolean {
  enter(ports);
  const job = new Job(intact(plan), [], ports, () => null);
  if (job.receipts.length === 0) job.move("planned", "received", null, { capability: plan.approval.capability });
  if (["dispatched", "unknown_effect", "recovering"].includes(job.state)) return false;
  if (!FINAL.includes(job.state)) {
    job.move("halted", reason, job.last.step, job.last.facts["confirmedStep"] === job.last.step ? job.last.facts : {});
    job.settle();
  }
  return true;
}
/** The job and step that a command belongs to, as one digest. */
export const intentOf = (job: string, step: number): string => digest({ job, step });

class Job {
  readonly plan: ChangePlan;
  readonly envelopes: readonly unknown[];
  readonly ports: Reading;
  readonly may: May;
  readonly id: string;
  readonly steps: readonly Step[];
  readonly scope: string;
  receipts: Receipt[];

  constructor(plan: ChangePlan, envelopes: readonly unknown[], ports: Reading, may: May) {
    this.plan = plan;
    this.envelopes = envelopes;
    this.ports = ports;
    this.may = may;
    this.id = plan.planDigest;
    this.steps = stepsOf(plan);
    this.scope = scopeOf(plan);
    this.receipts = [...ports.journal.read(this.id)];
  }

  *run(): Work<Report> {
    if (this.receipts.length === 0) this.move("planned", "received", null, { capability: this.plan.approval.capability });
    for (;;) {
      const waiting = yield* this.advance();
      if (waiting !== null || FINAL.includes(this.state)) {
        this.settle();
        return this.report(waiting);
      }
    }
  }

  get last(): Receipt {
    return this.receipts.at(-1)!;
  }
  get state(): State {
    return this.last.to;
  }

  move(to: State, reason: string, step: number | null = null, facts: JsonObject = {}): void {
    const entry: Entry = {
      at: this.ports.clock(), from: this.receipts.at(-1)?.to ?? null, to, reason, step,
      change: step === null ? null : this.steps[step]!.change, facts,
    };
    this.receipts.push(this.ports.journal.append(this.id, entry));
  }

  /** One transition, or the reason to wait. */
  *advance(): Work<string | null> {
    const { authority, provider, policy, preflights, clock } = this.ports;
    const stopped = authority.halted();
    switch (this.state) {
      case "planned": {
        if (stopped !== null) return this.end("halted", stopped);
        const result = validatePlan(this.plan, provider, policy, clock(), preflights);
        if (!result.valid) return this.end("failed", "validation_failed", { blockers: result.blockers.map((item) => ({ ...item })) });
        this.move("validated", "no_blockers", null, { current: result.currentDigest, blastRadius: result.blastRadius.length });
        return null;
      }
      case "validated":
        if (stopped !== null) return this.end("halted", stopped);
        this.move("awaiting_approval", `needs_${this.plan.approval.capability}`);
        return null;
      case "awaiting_approval":
        if (stopped !== null) return this.end("halted", stopped);
        return this.authorize();
      case "authorized":
        return yield* this.dispatch(0, {});
      case "dispatched":
        // The receipt exists but no answer does: the process ended in between. Whether it was sent is unknown.
        this.move("unknown_effect", "interrupted", this.last.step);
        return null;
      case "unknown_effect":
        return yield* this.reconcile(this.last.step!);
      case "verifying":
        return yield* this.verify(this.last.step!);
      default:
        return null;
    }
  }

  end(state: State, reason: string, facts: JsonObject = {}, step: number | null = null): null {
    this.move(state, reason, step, facts);
    return null;
  }

  /**
   * Every change needs its own approval, and nothing is claimed or sent until all of them count at the same moment. They
   * may arrive one by one: each is written down, and one that lapses or is withdrawn while the others are awaited is
   * missing again.
   */
  authorize(): string | null {
    const { journal, budget, clock } = this.ports;
    const now = clock();
    if (now >= this.plan.expiresAt) return this.end("failed", "plan_expired");
    const outdated = this.ports.fence?.outdated(this.plan) ?? null;
    if (outdated !== null) return this.end("failed", outdated);
    let problem: string | null = null;
    for (const envelope of this.envelopes) {
      const refused = this.accept(envelope, now); // Always asked, so one bad approval does not hide a good one.
      problem ??= refused;
    }
    const held = this.held(now);
    if (this.missing(now).length > 0) return problem ?? "approval_missing";
    // The environment may have changed hands since the first approval arrived.
    const wrong = held.map((item) => this.handOver(item.recovers)).find((code) => code !== null);
    if (wrong !== undefined) return wrong;
    const short = budget.reserve(this.id, this.plan.cost.estimatedMicrousd!, now);
    if (short !== null) return this.refuse(short);
    if (!journal.claim(this.scope, this.id, journal.holder(this.scope))) return "release_in_progress";
    const { recovers } = held[0]!;
    if (recovers !== null) this.takeOver(recovers);
    const approvals = held.map(({ target, approvalId, epoch, expiresAt }) => ({ target, approvalId, epoch, expiresAt }));
    this.move("authorized", "approved", null, { approvals, recovers, owner: journal.ownerLine(this.scope) as unknown as Json, reservedMicrousd: this.plan.cost.estimatedMicrousd });
    return null;
  }

  refuse(code: string): string {
    const before = this.receipts.filter((item) => item.reason.startsWith("approval_refused_")).length;
    if (before < MAX_REFUSALS) this.move("awaiting_approval", `approval_refused_${code}`);
    return code;
  }

  /** Writes one approval down, or says why it does not count. */
  accept(envelope: unknown, now: string): string | null {
    const { journal, authority } = this.ports;
    const approval = checkApproval(envelope, this.plan, authority, now);
    if (typeof approval === "string") return this.refuse(approval);
    const { target, approvalId, epoch, expiresAt, recovers } = approval;
    if (this.held(now).some((item) => item.approvalId === approvalId && item.target === target)) return null;
    const wrong = this.handOver(recovers);
    if (wrong !== null) return wrong === "nothing_to_recover" ? this.refuse(wrong) : wrong;
    if (!journal.spend(approval.nonce, digest({ job: this.id, target, approvalId }))) return this.refuse("approval_already_used");
    this.move("awaiting_approval", "approval_held", null, { target, approvalId, epoch, expiresAt, recovers });
    return null;
  }

  /** The newest approval of each change, in the order of the plan, as far as it still counts. */
  held(now: string): readonly Held[] {
    return this.plan.changes.flatMap((change) => {
      const newest = this.receipts.findLast((item) => item.reason === "approval_held" && item.facts["target"] === change.ref);
      const approval = newest?.facts as unknown as Held | undefined;
      return approval !== undefined && liveProblem(approval, this.ports.authority, now) === null ? [approval] : [];
    });
  }
  missing(now: string): readonly string[] {
    const held = new Set(this.held(now).map((item) => item.target));
    return this.plan.changes.map((change) => change.ref).filter((item) => !held.has(item));
  }

  /** An approval has to name exactly the job that this one takes the environment from, or none when it is free. */
  handOver(recovers: string | null): string | null {
    const { journal } = this.ports;
    const holder = journal.holder(this.scope);
    const mine = holder === this.id; // Taken before the process ended.
    const from = mine ? journal.previous(this.scope) : holder;
    if (from === null) return recovers === null ? null : "nothing_to_recover";
    if (recovers !== from) return "release_in_progress";
    return mine || RECOVERABLE.includes(journal.read(from).at(-1)!.to) ? null : "earlier_job_still_at_work";
  }

  /** Marks the earlier job as being recovered. This job owns the environment already, so nobody else can do the same. */
  takeOver(earlier: string): void {
    const { journal, clock } = this.ports;
    const last = journal.read(earlier).at(-1)!;
    if (last.to === "recovering" && last.facts["by"] === this.id) return;
    journal.append(earlier, { at: clock(), from: last.to, to: "recovering", reason: "recovery_approved", step: null, change: null, facts: { by: this.id } });
  }

  /** Withdrawing any approval stops the whole job. One that merely ran out matters only until its change is finished. */
  approvalProblem(step: number, now: string): string | null {
    const approvals = this.receipts.find((item) => item.to === "authorized")!.facts["approvals"] as unknown as readonly Held[];
    const at = this.plan.changes.findIndex((item) => item.ref === this.steps[step]!.change);
    for (const approval of approvals) {
      const problem = liveProblem(approval, this.ports.authority, now);
      const finished = this.plan.changes.findIndex((item) => item.ref === approval.target) < at;
      if (problem !== null && !(finished && problem === "approval_expired")) return problem;
    }
    return null;
  }
  change(step: number): PlannedChange {
    return this.plan.changes.find((item) => item.ref === this.steps[step]!.change)!;
  }

  /** Whether this very moment allows the step: true, or false when the job has ended here, or the reason to wait. */
  allowed(step: number, carried: JsonObject): boolean | string {
    const { authority, clock, fence, journal } = this.ports;
    const now = clock();
    const stopped = authority.halted();
    if (stopped !== null) return this.end("halted", stopped, carried, step) !== null;
    const later = this.may(this.steps[step]!);
    if (later !== null) return later;
    // Closed while this call was at work: it stops here, and its receipts stay as they are.
    const closed = fence?.closed() ?? null;
    if (closed !== null) return closed;
    const problem = fence?.outdated(this.plan) ?? this.approvalProblem(step, now) ?? (now >= this.plan.expiresAt ? "plan_expired" : null)
      ?? (journal.holder(this.scope) === this.id ? null : "environment_taken_over");
    return problem === null || this.end("failed", problem, carried, step) !== null;
  }

  /** A prerequisite has to still match the completed step, not the state it had before this job changed it. */
  dependencyProblem(change: PlannedChange, carried: JsonObject): string | null {
    const { provider } = this.ports;
    for (const ref of change.dependsOn) {
      const final = this.steps.findLastIndex((item) => item.change === ref);
      if (final === -1) return "dependency_unconfirmed";
      const proof = carried["confirmedStep"] === final ? carried : this.receipts.find((item) => item.facts["confirmedStep"] === final)?.facts;
      if (proof === undefined) return "dependency_unconfirmed";
      const current = provider.observe(ref);
      if (current === null || stateDigest(current) !== proof["confirmed"] ||
        (typeof proof["confirmedRevision"] === "number" && current.revision !== proof["confirmedRevision"])) return "dependency_changed";
    }
    for (const binding of change.bindingPreconditions ?? []) {
      const { current, problem } = readBinding(binding, this.plan, provider);
      if (current?.ref !== binding.expected?.ref) return "dependency_changed";
      if (problem !== null) return problem;
      if (binding.expected !== null && !change.dependsOn.includes(binding.expected.ref) &&
        (current?.digest !== binding.expected.digest || current.revision !== binding.expected.revision)) return "dependency_changed";
    }
    return null;
  }

  /** Everything is asked again right before a command: halt, approval, owner, and the exact state it starts from. */
  *dispatch(step: number, carried: JsonObject): Work<string | null> {
    const { provider, policy, preflights, clock } = this.ports;
    const first = this.allowed(step, carried);
    if (first !== true) return first === false ? null : first;
    const change = this.change(step);
    let before: string | null;
    try {
      yield { kind: "refresh", ref: change.ref };
      // Reading takes time, and a person may have stopped the job in it. From here to the command nothing waits any more.
      const still = this.allowed(step, carried);
      if (still !== true) return still === false ? null : still;
      const now = clock();
      const seen = provider.observe(change.ref);
      before = seen === null ? null : stateDigest(seen);
      const started = step > 0 && this.steps[step - 1]!.change === change.ref;
      if (!started) {
        const blockers = step === 0
          ? validatePlan(this.plan, provider, policy, now, preflights).blockers.map((item) => item.code)
          : [
              ...(before !== (change.expected?.digest ?? null) || (seen?.revision ?? null) !== (change.expected?.revision ?? null) ? ["remote_changed"] : []),
              ...(change.rollbackVersionDigest !== undefined && rollbackDigest(change, provider) !== change.rollbackVersionDigest ? ["rollback_version_changed"] : []),
              ...preflights.flatMap((check) => check(change, this.plan, provider, now, policy)),
            ];
        if (blockers.length > 0) return this.end("failed", blockers.includes("remote_changed") ? "remote_changed" : blockers[0]!, { ...carried, blockers: [...new Set(blockers)].sort() }, step);
      } else if (before !== carried["confirmed"] ||
        (typeof carried["confirmedRevision"] === "number" && seen?.revision !== carried["confirmedRevision"])) return this.end("failed", "remote_changed", carried, step);
      const dependency = this.dependencyProblem(change, carried);
      if (dependency !== null) return this.end("failed", dependency, { ...carried, blockers: [dependency] }, step);
    } catch (error) {
      if (error instanceof Refusal) throw error;
      return "readback_unavailable";
    }
    const intent = intentOf(this.id, step);
    this.move("dispatched", label(this.steps[step]!), step, { ...carried, intent, before });
    let answer: Answered;
    try {
      const command: Command = { intent, change, step: this.steps[step]!, version: this.uploadedVersion(change.ref) };
      answer = (yield { kind: "send", command }) as typeof answer;
    } catch (error) {
      if (error instanceof Rejected) return yield* this.afterRejection(step, before, error);
      this.move("unknown_effect", "answer_lost", step, { intent });
      return null;
    }
    this.move("verifying", "answered", step, { ...answer.facts, ...(answer.version === null ? {} : { version: answer.version }) });
    return null;
  }

  /** A refusal can still leave something behind, such as the first files of a migration. So it is read, not assumed. */
  *afterRejection(step: number, before: string | null, { reason, whole }: Rejected): Work<null> {
    const change = this.change(step);
    try {
      yield { kind: "refresh", ref: change.ref };
      const seen = this.ports.provider.observe(change.ref);
      if ((seen === null ? null : stateDigest(seen)) === before) return this.end("failed", reason, { effect: "none" }, step);
      const facts: JsonObject = { effect: "partial", ...(change.action === "migrate" ? { applied: appliedNames(seen?.state ?? null).length } : {}) };
      return this.end("failed", change.action === "migrate" ? "migration_partial" : "state_unexpected", facts, step);
    } catch {
      return this.end("failed", reason, { effect: whole ? "none" : "unknown" }, step);
    }
  }

  /** Reads only. A command that left no trace is not sent again, because it may still arrive. */
  *reconcile(step: number): Work<string | null> {
    const { provider } = this.ports;
    const change = this.change(step);
    const intent = intentOf(this.id, step);
    const before = this.receipts.findLast((item) => item.to === "dispatched")!.facts["before"] ?? null;
    try {
      yield { kind: "refresh", ref: change.ref };
      if (this.steps[step]!.kind === "upload") {
        const version = provider.uploaded(change.ref, intent);
        if (version === null) return this.end("failed", "effect_not_observed", { effect: "unknown", intent }, step);
        this.move("verifying", "found_by_intent", step, { version });
        return null;
      }
      const seen = provider.observe(change.ref);
      const now = seen === null ? null : stateDigest(seen);
      if (this.matches(step, seen?.state ?? null)) {
        // Their resource may go away again, and our command can still arrive then.
        if (change.action === "create" && !provider.madeByUs(change.ref)) return this.end("failed", "made_by_somebody_else", { effect: "unknown", intent }, step);
        if (now !== before) {
          this.move("verifying", "found_by_state", step);
          return null;
        }
        // A new secret value looks like the old one from outside, so finding it proves nothing.
        return this.end("failed", "effect_not_visible", { effect: "unknown", intent }, step);
      }
      if (now === before) return this.end("failed", "effect_not_observed", { effect: "unknown", intent }, step);
      if (change.action === "migrate") return this.end("failed", "migration_partial", { effect: "partial", applied: appliedNames(seen?.state ?? null).length }, step);
      return this.end("failed", "state_unexpected", { effect: "unknown" }, step);
    } catch (error) {
      if (error instanceof Refusal) throw error;
      return "readback_unavailable";
    }
  }

  uploadedVersion(ref: string): string | null {
    const found = this.receipts.find((item) => item.change === ref && typeof item.facts["version"] === "string");
    return (found?.facts["version"] as string | undefined) ?? null;
  }

  /** Is the resource in the state that this step should leave? */
  matches(step: number, state: Json): boolean {
    const change = this.change(step);
    const now = this.steps[step]!;
    if (now.kind === "apply") {
      const { state: wanted, ignore } = predict(change, change.expected?.state ?? null);
      const without = (value: Json): Json => (value === null || typeof value !== "object" || Array.isArray(value) ? value : Object.fromEntries(Object.entries(value).filter(([key]) => !ignore.includes(key))));
      return same(without(state), without(wanted));
    }
    const base = change.expected!.state as JsonObject & { active: readonly JsonObject[] };
    const old = base.active[0]!["version"]!;
    const mine = this.uploadedVersion(change.ref) ?? "";
    const active: Json = now.kind === "upload" ? base.active
      : now.kind === "rollback" ? [{ version: (change.desired as { version: string }).version, percent: 100 }]
      : now.percent === 100 ? [{ version: mine, percent: 100 }]
      : [{ version: mine, percent: now.percent }, { version: old, percent: 100 - now.percent }];
    return same(state, { ...base, active });
  }

  *verify(step: number): Work<string | null> {
    // Confirmed at the end of an earlier call, which was not allowed to send the next step.
    if (this.last.facts["confirmedStep"] === step) return yield* this.dispatch(step + 1, this.last.facts);
    const { provider, clock, release, knownGood } = this.ports;
    const change = this.change(step);
    const now = this.steps[step]!;
    let after: string | null;
    let revision: number | null;
    const awaited = this.last.facts["awaitsHealth"] === true;
    try {
      yield { kind: "refresh", ref: change.ref };
      const closed = this.ports.fence?.closed() ?? null;
      if (closed !== null) return closed;
      const seen = provider.observe(change.ref);
      after = seen === null ? null : stateDigest(seen);
      revision = seen?.revision ?? null;
      if (awaited) {
        if (seen === null) return "readback_unavailable";
        if (after !== this.last.facts["readBack"] || revision !== this.last.facts["readBackRevision"]) {
          return this.end("failed", "readback_differs", { effect: "unexpected" }, step);
        }
      }
      if (now.kind === "upload") {
        const mine = provider.versions(change.ref).find((item) => item.version === this.uploadedVersion(change.ref));
        const wanted = change.desired as { bundleDigest: string; configDigest: string };
        if (mine?.bundleDigest !== wanted.bundleDigest || mine.configDigest !== wanted.configDigest) return this.end("failed", "wrong_artifact", { effect: "uploaded_not_active" }, step);
      }
      if (!this.matches(step, seen?.state ?? null)) {
        if (change.action === "migrate") return this.end("failed", "migration_partial", { effect: "partial", applied: appliedNames(seen?.state ?? null).length }, step);
        return this.end("failed", "readback_differs", { effect: "unexpected" }, step);
      }
      if (now.kind === "traffic" || now.kind === "rollback") {
        const version = now.kind === "rollback" ? (change.desired as { version: string }).version : this.uploadedVersion(change.ref)!;
        const wanted = now.kind === "rollback" ? (knownGood.get(version) ?? null) : release;
        let body: unknown;
        try {
          body = yield { kind: "health", ref: change.ref, version };
        } catch (error) {
          if (!(error instanceof NotAsked)) throw error;
          const closed = this.ports.fence?.closed() ?? null;
          if (closed !== null) return closed;
          // The new state is read back, but nobody has asked the version itself yet. Nothing goes on before that.
          if (!awaited) this.move("verifying", "health_awaited", step, { awaitsHealth: true, readBack: after, readBackRevision: revision });
          return "health_awaited";
        }
        const closed = this.ports.fence?.closed() ?? null;
        if (closed !== null) return closed;
        const verdict = wanted === null ? "version_mismatch" : checkReadback(body, wanted);
        if (verdict !== "match") return this.end("failed", verdict, { effect: "active", observedDigest: after, answered: identityOf(body) as unknown as Json }, step);
      }
    } catch (error) {
      if (error instanceof Refusal) throw error;
      return "readback_unavailable";
    }
    const sent = this.receipts.findLast((item) => item.to === "dispatched")!.at;
    if (clock() < later(sent, propagationSeconds(change))) return "propagation_pending";
    const facts: JsonObject = { confirmed: after, confirmedRevision: revision, confirmedStep: step };
    if (step + 1 === this.steps.length) {
      this.move("verified", "read_back", step, facts);
      return null;
    }
    // The confirmation travels with the receipt of the next command, so there is no gap between them.
    const wait = this.may(this.steps[step + 1]!);
    if (wait !== null) {
      this.move("verifying", "step_confirmed", step, facts);
      return wait;
    }
    return yield* this.dispatch(step + 1, facts);
  }

  /**
   * Frees the environment when nothing is left to look at, and closes the job that this one recovered. A recovery that did
   * not succeed keeps the environment, even if it sent nothing: what it was meant to repair is still broken.
   */
  settle(): void {
    const { journal, clock } = this.ports;
    const report = this.report(null);
    // The owner lines say it too, because a process can end after it took the environment and before it wrote its receipt.
    const earlier = this.receipts.find((item) => item.to === "authorized")?.facts["recovers"]
      ?? (journal.holder(this.scope) === this.id ? journal.previous(this.scope) : null);
    const untouched = ["failed", "halted"].includes(this.state) && report.landed.length === 0 && report.unresolved.length === 0;
    if (this.state === "verified" || (untouched && typeof earlier !== "string")) journal.release(this.scope, this.id);
    if (typeof earlier !== "string" || !["verified", "failed", "halted"].includes(this.state)) return;
    if (journal.read(earlier).at(-1)?.to !== "recovering") return;
    journal.append(earlier, { at: clock(), from: "recovering", to: "failed", reason: this.state === "verified" ? "recovered" : "recovery_failed", step: null, change: null, facts: { by: this.id } });
  }

  report(waiting: string | null): Report {
    const landed: Report["landed"][number][] = [];
    const unresolved: string[] = [];
    for (const [index, item] of this.receipts.entries()) {
      if (item.to !== "dispatched") continue;
      const step = this.steps[item.step!]!;
      const rest = this.receipts.slice(index + 1);
      const following = rest.findIndex((other) => other.to === "dispatched");
      const outcome = following === -1 ? rest : rest.slice(0, following);
      const end = outcome.findLast((other) => other.to !== "recovering" && other.from !== "recovering");
      const confirmation = rest.find((other) => other.facts["confirmedStep"] === item.step);
      const confirmed = confirmation !== undefined;
      const observedDigest = confirmation?.facts["confirmed"] ?? end?.facts["observedDigest"];
      const effect = end?.to === "failed" && !confirmed ? end.facts["effect"] : null;
      if (confirmed || outcome.some((other) => other.to === "verifying") || effect === "partial" || effect === "unexpected") landed.push({ change: step.change, step: label(step), confirmed, ...(typeof observedDigest === "string" ? { observedDigest } : {}) });
      if (!confirmed && (effect === "unknown" || effect === "unexpected" || end === undefined || end.to === "unknown_effect")) unresolved.push(`${step.change} ${label(step)}`);
    }
    return {
      integration: "simulated", qualifies: false, job: this.id, state: this.state, reason: this.last.reason, waiting,
      missing: this.state === "awaiting_approval" ? this.missing(this.ports.clock()) : [],
      landed, unresolved, claims: { dataRestored: false, secretValueVerified: false, live: false },
      receipts: this.receipts.length, head: this.last.digest,
    };
  }
}
