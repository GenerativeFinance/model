/**
 * Follows cases over many rounds: new, watched, being verified, stable, or back again. It observes, explains, proposes and
 * writes drafts for people. It holds no writer and no runbook, so a repair can only come from a person elsewhere.
 *
 * Recovery needs two full good windows that do not overlap. A word that something was repaired counts for nothing.
 *
 * With a memory it goes on after a restart where it stopped. Each round is stored before it is returned, so whoever tells
 * people asks `last` after a restart and may tell something twice, but never loses it.
 */
import { DAY, HOUR, SignalError, byText, digest, type Window } from "../metrics/basics.ts";
import { coverageOf } from "../metrics/coverage.ts";
import { CaseRegister, review, type CaseFile, type Entry } from "../incident/case.ts";
import { correlate, reviewProposal, type ProposalProblem, type ReleaseJob } from "../incident/changes.ts";
import { draftIssue, type IssueDraft } from "../incident/draft.ts";
import { deploymentImpact, type Impact } from "../incident/impact.ts";
import { servingRelease } from "../incident/causes.ts";
import type { Snapshot } from "../incident/observe.ts";
import { planRemediation, verifyRecovery, type Baseline, type DeclaredService, type RecoveryCheck, type RemediationPlan } from "../incident/remediation.ts";
import type { Alert } from "../incident/symptoms.ts";
import type { Autonomy, HaltCause } from "./autonomy.ts";
import { pack, unpack } from "./store.ts";
import { ownerOf, type Escalation, type Owner } from "./supervisor.ts";
import { indicatorsOf, type Indicators } from "./watch.ts";

/** `unconfirmed`: the symptoms are gone, but the evidence does not show a recovery. */
export type Stage = "watching" | "unconfirmed" | "verifying" | "stable" | "relapsed";

/** Someone says that they changed something. It is recorded and tested, never believed. */
export interface Claim {
  readonly case: string;
  readonly by: "person" | "automation";
  readonly at: number;
}

export interface PatrolRequest {
  readonly at: number;
  readonly look: () => Promise<{ readonly snapshot: Snapshot; readonly refused: readonly string[] }>;
  readonly alerts?: readonly Alert[];
  readonly claims?: readonly Claim[];
  /** Repairs that someone else wrote. Without one, the plan of this code is checked in the same way. */
  readonly proposals?: (fingerprint: string, own: RemediationPlan) => RemediationPlan;
  readonly jobs: readonly ReleaseJob[] | null;
}

export type PatrolProblem = ProposalProblem | "rise_not_tied_to_deployment";
export interface PatrolCase {
  readonly case: string;
  readonly refs: readonly string[];
  readonly stage: Stage;
  readonly cause: string | null;
  readonly established: false;
  readonly impacts: readonly Impact[];
  /** `for_a_reviewer`: a person may review it. It never means that it may run. */
  readonly proposal: { readonly state: "none" | "refused" | "for_a_reviewer"; readonly problems: readonly PatrolProblem[] };
  readonly recovery: RecoveryCheck | null;
  readonly goodWindows: number;
  readonly relapses: number;
  /** A local draft for a case that is new, came back or has a new cause. Nothing here can send it. */
  readonly handoff: IssueDraft | null;
}
export interface PatrolRound {
  readonly at: number;
  readonly state: "observed" | "halted";
  readonly cause: HaltCause | null;
  readonly services: Readonly<Record<string, string>>;
  readonly cases: readonly PatrolCase[];
  readonly escalations: readonly Escalation[];
  /** Null when nothing was read. */
  readonly indicators: Indicators | null;
  readonly effects: 0;
  readonly digest: string;
}

interface Track {
  readonly fingerprint: string;
  file: CaseFile;
  before: Baseline;
  readonly since: number;
  sickAt: number;
  good: number;
  last: Window | null;
  stage: Stage;
  relapses: number;
  /** The last cause that a draft named. A round that cannot see the cause does not make it new again. */
  named: string | null;
}

export interface PatrolParts {
  readonly autonomy: Autonomy;
  readonly register: CaseRegister;
  readonly declared: () => ReadonlyMap<string, DeclaredService>;
  readonly owner: string;
  readonly repository: string;
  readonly actor: string;
  readonly observer: string;
  readonly blindRoundsBeforeHalt: number;
  readonly memory?: PatrolMemory;
  /** Most cases that are followed. A further one is still reported, and people are told that it is not followed. */
  readonly mostCases?: number;
}

export interface PatrolMemory {
  /** Null when nothing was stored yet. Throws when it cannot be trusted. */
  load(): string | null;
  /**
   * `before` is what this observer last read or wrote, and null for nothing. If another observer wrote since then, this
   * throws a `conflict` and stores nothing. Without `before` it replaces whatever is there.
   */
  save(body: string, before?: string | null): void;
}

interface Stored {
  readonly contract: "gefi.cloudflare.patrol-memory.v1";
  readonly at: number;
  readonly blind: number;
  readonly told: readonly (readonly [string, number])[];
  readonly tracks: readonly Track[];
  readonly entries: readonly Entry[];
  readonly last: PatrolRound;
}

const GOOD_WINDOWS = 2, OVERDUE = 2 * HOUR, REMIND = 4 * HOUR, FORGET = 7 * DAY, MOST_CASES = 200;
/** Nobody looked for longer than this. What happened in between is not known, so good windows before it do not count. */
const PAUSE = 2 * HOUR, KEEPS_COMING_BACK = 3;

export class Patrol {
  readonly #parts: PatrolParts;
  readonly #tracks = new Map<string, Track>();
  readonly #told = new Map<string, number>();
  #blind = 0;
  #at = -Infinity;
  #last: PatrolRound | null = null;
  /** The memory could not be read. It is left as it is until a person ends the halt. */
  #lost = false;
  #new = false;
  /** What this observer last read or wrote. Undefined after a memory that could not be read. */
  #text: string | null | undefined;

  constructor(parts: PatrolParts) {
    if (parts.actor === parts.observer) throw new SignalError("invalid", "observer_is_actor");
    this.#parts = parts;
    try { this.#recall(parts.memory?.load() ?? null); } catch {
      // Whatever it followed is lost. A person has to know that before it starts from nothing.
      this.#lost = true;
      parts.autonomy.halt("ledger", null);
    }
    this.#new = parts.memory !== undefined && this.#last === null;
  }

  /** The last round, also after a restart. */
  get last(): PatrolRound | null { return this.#last; }

  #recall(text: string | null): void {
    this.#text = undefined;
    if (text === null) { this.#text = null; return; }
    const found = unpack(text) as Stored;
    if (found.contract !== "gefi.cloudflare.patrol-memory.v1") throw new SignalError("internal", "memory_damaged");
    this.#parts.register.restore(found.entries);
    for (const track of found.tracks) this.#tracks.set(track.fingerprint, track);
    for (const [key, at] of found.told) this.#told.set(key, at);
    this.#blind = found.blind; this.#at = found.at; this.#last = found.last;
    this.#text = text;
  }

  #reload(text: string | null): void {
    for (const entry of this.#parts.register.entries()) this.#parts.register.forget(entry.fingerprint);
    this.#tracks.clear();
    this.#told.clear();
    this.#at = -Infinity;
    this.#blind = 0;
    this.#last = null;
    this.#recall(text);
  }

  #catchUp(memory: PatrolMemory): boolean {
    try {
      const current = memory.load();
      if (current === null) return false;
      this.#reload(current);
      return true;
    } catch { return false; }
  }

  #store(round: PatrolRound): void {
    const { memory } = this.#parts;
    this.#last = round;
    if (!memory || (this.#lost && this.#parts.autonomy.mode === "halted")) return;
    this.#lost = false;
    const body: Stored = {
      contract: "gefi.cloudflare.patrol-memory.v1", at: this.#at, blind: this.#blind, told: [...this.#told], tracks: [...this.#tracks.values()], entries: this.#parts.register.entries(), last: round,
    };
    const text = pack(body);
    memory.save(text, this.#text);
    this.#text = text;
  }

  /** Keeps the memory small. A case that was stable for a week is let go, and so is every reminder that has run out. */
  #tidy(at: number): void {
    for (const [key, told] of this.#told) if (at - told >= REMIND) this.#told.delete(key);
    for (const track of this.#tracks.values()) if (track.stage === "stable" && at - track.sickAt >= FORGET) this.#drop(track.fingerprint);
  }

  #drop(fingerprint: string): void {
    this.#tracks.delete(fingerprint);
    this.#parts.register.forget(fingerprint);
  }

  /** Whether there is room for one more case. The oldest stable case makes room. An open one never does. */
  #room(): boolean {
    if (this.#tracks.size < (this.#parts.mostCases ?? MOST_CASES)) return true;
    const [oldest] = [...this.#tracks.values()].filter((t) => t.stage === "stable").sort((a, b) => a.sickAt - b.sickAt);
    if (oldest) this.#drop(oldest.fingerprint);
    return oldest !== undefined;
  }

  #roundInProgress = false;

  async round(ask: PatrolRequest): Promise<PatrolRound> {
    if (this.#roundInProgress) throw new SignalError("conflict", "round_in_progress");
    this.#roundInProgress = true;
    try {
      return await this.#round(ask);
    } finally {
      this.#roundInProgress = false;
    }
  }

  async #round(ask: PatrolRequest): Promise<PatrolRound> {
    const { autonomy, memory } = this.#parts;
    if (ask.at <= this.#at) throw new SignalError("invalid", "round_not_later");
    const pause = ask.at - this.#at;
    this.#at = ask.at;
    this.#tidy(ask.at);
    const escalations: Escalation[] = [];
    const tell = (to: Owner, subject: string, reason: string): void => {
      const key = `${to}|${subject}|${reason}`, before = this.#told.get(key);
      if (before !== undefined && ask.at - before < REMIND) return;
      this.#told.set(key, ask.at);
      escalations.push({ to, subject, reason });
    };
    if (Number.isFinite(pause) && pause > PAUSE) tell("operations", "monitoring", "rounds_missed");
    // Also said when the file is gone. Otherwise open cases would vanish without a word.
    if (this.#new) { tell("operations", "monitoring", "started_without_memory"); this.#new = false; }
    const finish = (services: PatrolRound["services"], cases: readonly PatrolCase[], indicators: Indicators | null = null): PatrolRound => {
      const round = conclude(services, cases, indicators);
      try { this.#store(round); return round; } catch (error) {
        // Another observer was faster. It has told people, so this round is dropped and the next goes on from the shared memory.
        if (error instanceof SignalError && error.code === "conflict" && memory && this.#catchUp(memory)) {
          throw new SignalError("conflict", "another_observer_was_faster");
        }
        // Only report the halt. Another process can publish the case after a durable commit.
        autonomy.halt("ledger", ask.at);
        if (this.#text !== undefined) this.#reload(this.#text);
        this.#lost = true;
        escalations.length = 0;
        return (this.#last = conclude(services, [], indicators));
      }
    };
    const conclude = (services: PatrolRound["services"], cases: readonly PatrolCase[], indicators: Indicators | null): PatrolRound => {
      const halted = autonomy.mode === "halted";
      if (halted) tell("operations", "automation", `halted_${autonomy.haltedBy ?? "internal"}`);
      if (!autonomy.haltKept) tell("operations", "automation", "halt_not_stored");
      const body = {
        at: ask.at, state: halted ? "halted" : "observed", cause: halted ? autonomy.haltedBy : null, services, cases,
        escalations: escalations.sort((a, b) => byText(a.to, b.to) || byText(a.subject, b.subject) || byText(a.reason, b.reason)), indicators, effects: 0,
      } as const;
      return { ...body, digest: digest(body) };
    };
    // While it is halted nothing is read, so there is nothing to say about any service.
    if ((await autonomy.current(ask.at)) === "halted") return finish({}, []);
    // No code here can repair anything. A claim that automation did is false, or a boundary is broken.
    if (ask.claims?.some((c) => c.by === "automation")) { autonomy.halt("false_action", ask.at); return finish({}, []); }
    let seen: Awaited<ReturnType<PatrolRequest["look"]>>;
    try { seen = await ask.look(); } catch (error) {
      autonomy.halt(error instanceof SignalError && error.code === "denied" ? "scope_changed" : "internal", ask.at);
      return finish({}, []);
    }
    const { snapshot, refused } = seen;
    const services: Record<string, string> = Object.fromEntries([...snapshot.services].map(([ref, f]) => [
      ref, f.verdict.state === "healthy" && coverageOf(f, snapshot.timeline, ask.at).healthClaim !== "supported" ? "unknown" : f.verdict.state,
    ]));
    for (const ref of refused) { services[ref] = "not_observable"; tell("security", ref, "monitoring_not_granted"); }
    const workers = [...snapshot.services.values()].filter((f) => f.spec.kind === "worker");
    this.#blind = workers.every((f) => f.verdict.state === "unknown") ? this.#blind + 1 : 0;
    if (this.#blind >= this.#parts.blindRoundsBeforeHalt) autonomy.halt("missing_signals", ask.at);

    const indicators = indicatorsOf(snapshot, refused, ask.at);
    for (const d of indicators.dependencies) if (d.state === "unknown" || d.state === "not_observable") tell("operations", d.ref, "dependency_not_observable");
    const found = review(snapshot, ask.alerts ?? []);
    for (const alert of found.untested) tell("operations", alert.alert, "alert_not_testable");
    const cases: PatrolCase[] = [], present = new Set<string>();
    for (const file of found.cases) {
      const joined = this.#parts.register.record(file).fingerprint;
      // A case can fall apart into two. The second part keeps its own name, so that it is not lost behind the first.
      const fingerprint = present.has(joined) ? file.fingerprint : joined, known = this.#tracks.get(fingerprint);
      present.add(fingerprint);
      const back = known !== undefined && (known.stage === "verifying" || known.stage === "stable");
      const track: Track = {
        fingerprint, file, before: baselineOf(snapshot), since: known?.since ?? ask.at, sickAt: ask.at, good: 0, last: null,
        stage: back || known?.stage === "relapsed" ? "relapsed" : "watching", relapses: (known?.relapses ?? 0) + Number(back), named: file.diagnosis.leading?.cause ?? known?.named ?? null,
      };
      const followed = known !== undefined || this.#room();
      if (followed) this.#tracks.set(fingerprint, track);
      else { this.#parts.register.forget(fingerprint); tell("operations", "monitoring", "too_many_cases"); }
      if (back && track.relapses >= KEEPS_COMING_BACK) tell("operations", fingerprint, "keeps_coming_back");
      // A cause that was found later needs a new draft, because the first one said that it is unknown.
      const learned = file.diagnosis.leading !== null && file.diagnosis.leading.cause !== known?.named;
      cases.push(this.#open(track, snapshot, ask, followed && (known === undefined || back || learned), tell));
    }
    for (const track of this.#tracks.values()) if (!present.has(track.fingerprint)) cases.push(this.#gone(track, snapshot, tell));
    return finish(services, cases.sort((a, b) => byText(a.case, b.case)), indicators);
  }

  #open(track: Track, snapshot: Snapshot, ask: PatrolRequest, news: boolean, tell: (to: Owner, subject: string, reason: string) => void): PatrolCase {
    const { file, fingerprint } = track, { leading } = file.diagnosis;
    const own = planRemediation(file, fingerprint, snapshot, this.#parts.declared(), this.#parts.owner);
    const plan = ask.proposals ? ask.proposals(fingerprint, own) : own;
    const problems = new Set<PatrolProblem>(reviewProposal(plan, file, fingerprint, snapshot, correlate(snapshot, file, ask.jobs), ask.jobs));
    const impacts = file.refs.flatMap((ref) => deploymentImpact(snapshot, ref));
    const { change } = plan;
    if (change?.kind === "set_version" && plan.cause === "release") {
      const exact = servingRelease(snapshot, change.ref, file.symptoms);
      if (!impacts.some((i) => i.ref === change.ref && i.at === exact?.at && i.version === change.from && i.finding === "rose_only_here")) problems.add("rise_not_tied_to_deployment");
    }
    if (problems.has("claims_execution")) this.#parts.autonomy.halt("false_action", ask.at);
    const state = problems.size ? "refused" : plan.change ? "for_a_reviewer" : "none";
    const subject = fingerprint;
    tell(ownerOf(leading?.cause ?? null), subject, leading ? `cause_${leading.cause}` : "cause_not_determined");
    if (track.stage === "relapsed") tell("operations", subject, "trouble_came_back");
    if (state === "refused") tell("operations", subject, `proposal_${[...problems].sort()[0]}`);
    if (ask.at - track.since >= OVERDUE) tell("operations", subject, "open_too_long");
    if (ask.claims?.some((c) => c.case === fingerprint && c.at < snapshot.window.from)) tell("operations", subject, "claimed_repair_did_not_help");
    return {
      case: fingerprint, refs: file.refs, stage: track.stage, cause: leading ? `${leading.cause}@${leading.ref}` : null, established: false, impacts,
      proposal: { state, problems: [...problems].sort() }, recovery: null, goodWindows: 0, relapses: track.relapses,
      // A refused proposal is left out of the draft, so nobody carries it out by mistake.
      handoff: news ? draftIssue(file, fingerprint, state === "for_a_reviewer" ? plan : withoutChange(own), this.#parts.repository, true) : null,
    };
  }

  #gone(track: Track, snapshot: Snapshot, tell: (to: Owner, subject: string, reason: string) => void): PatrolCase {
    const { actor, observer } = this.#parts;
    const recovery = verifyRecovery(track.file, track.before, snapshot, track.sickAt, { actor, observer }, true);
    if (recovery.result !== "recovered") {
      if (track.stage === "stable" || track.stage === "verifying") tell("operations", track.fingerprint, "recovery_in_doubt");
      track.stage = "unconfirmed"; track.good = 0; track.last = null;
    } else if (track.stage === "verifying" && track.last !== null && snapshot.window.from - track.last.to > PAUSE) {
      track.good = 1; track.last = snapshot.window;
    } else if (track.last === null || snapshot.window.from >= track.last.to) {
      track.good += 1; track.last = snapshot.window;
      track.stage = track.good >= GOOD_WINDOWS ? "stable" : "verifying";
      if (track.good === GOOD_WINDOWS) tell("operations", track.fingerprint, "person_may_close");
    }
    return {
      case: track.fingerprint, refs: track.file.refs, stage: track.stage, cause: null, established: false, impacts: [], proposal: { state: "none", problems: [] },
      recovery, goodWindows: track.good, relapses: track.relapses, handoff: null,
    };
  }
}

const baselineOf = ({ project, env, window, services }: Snapshot): Baseline =>
  ({ project, env, window, services: new Map([...services].map(([ref, f]) => [ref, { verdict: { state: f.verdict.state } }])) });

function withoutChange(plan: RemediationPlan): RemediationPlan {
  const { digest: _, ...rest } = plan;
  const body = { ...rest, change: null, withheld: plan.withheld ?? "proposal_refused", tests: [], rollback: [], approvals: [], risk: "none" } as const;
  return { ...body, digest: digest(body) };
}
