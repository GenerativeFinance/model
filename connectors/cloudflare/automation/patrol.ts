/**
 * Follows cases over many rounds: new, watched, being verified, stable, or back again. It observes, explains, proposes and
 * writes drafts for people. It holds no writer and no runbook, so a repair can only come from a person elsewhere.
 *
 * Recovery needs two full good windows that do not overlap. A word that something was repaired counts for nothing.
 */
import { HOUR, SignalError, byText, digest, type Window } from "../metrics/basics.ts";
import { coverageOf } from "../metrics/coverage.ts";
import { CaseRegister, review, type CaseFile } from "../incident/case.ts";
import { correlate, reviewProposal, type ProposalProblem, type ReleaseJob } from "../incident/changes.ts";
import { draftIssue, type IssueDraft } from "../incident/draft.ts";
import { deploymentImpact, type Impact } from "../incident/impact.ts";
import type { Snapshot } from "../incident/observe.ts";
import { planRemediation, verifyRecovery, type DeclaredService, type RecoveryCheck, type RemediationPlan } from "../incident/remediation.ts";
import type { Alert } from "../incident/symptoms.ts";
import type { Autonomy, HaltCause } from "./autonomy.ts";
import { ownerOf, type Escalation, type Owner } from "./supervisor.ts";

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
  readonly effects: 0;
  readonly digest: string;
}

interface Track {
  readonly fingerprint: string;
  file: CaseFile;
  before: Snapshot;
  readonly since: number;
  sickAt: number;
  good: number;
  last: Window | null;
  stage: Stage;
  relapses: number;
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
}

const GOOD_WINDOWS = 2, OVERDUE = 2 * HOUR, REMIND = 4 * HOUR;

export class Patrol {
  readonly #parts: PatrolParts;
  readonly #tracks = new Map<string, Track>();
  readonly #told = new Map<string, number>();
  #blind = 0;
  #at = -Infinity;

  constructor(parts: PatrolParts) {
    if (parts.actor === parts.observer) throw new SignalError("invalid", "observer_is_actor");
    this.#parts = parts;
  }

  async round(ask: PatrolRequest): Promise<PatrolRound> {
    const { autonomy } = this.#parts;
    if (ask.at <= this.#at) throw new SignalError("invalid", "round_not_later");
    this.#at = ask.at;
    const escalations: Escalation[] = [];
    const tell = (to: Owner, subject: string, reason: string): void => {
      const key = `${to}|${subject}|${reason}`, before = this.#told.get(key);
      if (before !== undefined && ask.at - before < REMIND) return;
      this.#told.set(key, ask.at);
      escalations.push({ to, subject, reason });
    };
    const finish = (services: PatrolRound["services"], cases: readonly PatrolCase[]): PatrolRound => {
      const halted = autonomy.mode === "halted";
      if (halted) tell("operations", "automation", `halted_${autonomy.haltedBy ?? "internal"}`);
      const body = {
        at: ask.at, state: halted ? "halted" : "observed", cause: halted ? autonomy.haltedBy : null, services, cases,
        escalations: escalations.sort((a, b) => byText(a.to, b.to) || byText(a.subject, b.subject) || byText(a.reason, b.reason)), effects: 0,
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
        fingerprint, file, before: snapshot, since: known?.since ?? ask.at, sickAt: ask.at, good: 0, last: null,
        stage: back || known?.stage === "relapsed" ? "relapsed" : "watching", relapses: (known?.relapses ?? 0) + Number(back),
      };
      this.#tracks.set(fingerprint, track);
      // A cause that was found later needs a new draft, because the first one said that it is unknown.
      const learned = file.diagnosis.leading !== null && file.diagnosis.leading.cause !== known?.file.diagnosis.leading?.cause;
      cases.push(this.#open(track, snapshot, ask, known === undefined || back || learned, tell));
    }
    for (const track of this.#tracks.values()) if (!present.has(track.fingerprint)) cases.push(this.#gone(track, snapshot, tell));
    return finish(services, cases.sort((a, b) => byText(a.case, b.case)));
  }

  #open(track: Track, snapshot: Snapshot, ask: PatrolRequest, news: boolean, tell: (to: Owner, subject: string, reason: string) => void): PatrolCase {
    const { file, fingerprint } = track, { leading } = file.diagnosis;
    const own = planRemediation(file, fingerprint, snapshot, this.#parts.declared(), this.#parts.owner);
    const plan = ask.proposals ? ask.proposals(fingerprint, own) : own;
    const problems = new Set<PatrolProblem>(reviewProposal(plan, file, fingerprint, snapshot, correlate(snapshot, file, ask.jobs), ask.jobs));
    const impacts = file.refs.flatMap((ref) => deploymentImpact(snapshot, ref));
    const target = plan.change?.kind === "set_version" ? plan.change.ref : null;
    if (target !== null && plan.cause === "release" && !impacts.some((i) => i.ref === target && i.finding === "rose_only_here")) problems.add("rise_not_tied_to_deployment");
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

function withoutChange(plan: RemediationPlan): RemediationPlan {
  const { digest: _, ...rest } = plan;
  const body = { ...rest, change: null, withheld: plan.withheld ?? "proposal_refused", tests: [], rollback: [], approvals: [], risk: "none" } as const;
  return { ...body, digest: digest(body) };
}
