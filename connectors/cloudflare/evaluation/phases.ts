/**
 * How far has one candidate come? The gates of model issue #48 are cumulative, so an answer needs the whole history.
 *
 * Everything that arrives here is a document from outside. One that does not parse stops the answer, because it could be
 * the rejection that somebody lost. The result says which phase is complete. It never says that an operation may run.
 */

import { z } from 'zod';
import { canonical, digest } from '../contracts/v1/canonical.ts';
import { evaluate, GATES, principal, type Evidence, type Gate, type RequirementState } from './gates.ts';

export const ORDER = ['read_only', 'development', 'security', 'supervised_production', 'bounded_autonomy'] as const satisfies readonly Gate[];
/** Changes with every threshold and every sentence of the criteria. */
export const CRITERIA = digest(ORDER.map((gate) => [gate, GATES[gate].map((r) => [r.id, r.text, r.cases, String(r.minimum), r.live ?? false, r.critical ?? false])]));

const Sha = z.string().regex(/^[0-9a-f]{64}$/);
const Id = z.string().regex(/^[A-Za-z0-9][A-Za-z0-9._:/@+#-]{0,127}$/);
const Time = z.iso.datetime({ precision: 0 });
const Count = z.number().int().min(0).max(1_000_000);
const EvidenceRecord = z.strictObject({
  requirement: Id, integration: z.enum(['mock', 'live']), cases: Count, good: Count,
  /** Null: nobody counted. */
  criticalMisses: Count.nullable(),
  /** Digest of the cases and their results. */
  set: Sha, from: Time, until: Time, source: z.string().trim().min(1).max(500), producedBy: Id,
}).refine((e) => e.good <= e.cases && (e.criticalMisses === null || e.criticalMisses <= e.cases) && e.from < e.until);
export type EvidenceRecord = z.infer<typeof EvidenceRecord>;
const Body = z.strictObject({
  contract: z.literal('cf.qualification.phase.v1'), gate: z.enum(ORDER),
  candidate: Sha, project: Id, environment: Id, criteria: Sha,
  /** Commit of the code that judged. */
  evaluator: z.string().regex(/^[0-9a-f]{40}$/),
  /** Digest of the accepted record of the phase before. Null only for the first. */
  after: Sha.nullable(),
  validFrom: Time, validUntil: Time, evidence: z.array(EvidenceRecord).max(1000),
}).refine((b) => b.validFrom < b.validUntil);
export type PhaseBody = z.infer<typeof Body>;
const PhaseReview = z.strictObject({
  record: Sha, reviewer: Id, reviewerKind: z.enum(['human', 'agent', 'service']), decision: z.enum(['accept', 'reject']), reviewedAt: Time, expiresAt: Time,
}).refine((r) => r.reviewedAt < r.expiresAt);
const PhaseRecord = z.strictObject({ body: Body, reviews: z.array(PhaseReview).max(20) });
export type PhaseRecord = z.infer<typeof PhaseRecord>;

const sorted = <T>(rows: readonly T[]): T[] => rows.map((row) => ({ row, key: canonical(row) }))
  .sort((a, b) => a.key < b.key ? -1 : a.key > b.key ? 1 : 0).map(({ row }) => row);
/** The order of the evidence makes no difference. Everything else in the body does. */
export const recordDigest = (body: PhaseBody): string => digest({ ...body, evidence: sorted(body.evidence) });
/** A host-controlled review register stores this identity after authenticating the reviewer and their decision. */
export const reviewDigest = (review: z.infer<typeof PhaseReview>): string => digest(review);

export interface Question {
  readonly candidate: string;
  readonly project: string;
  /** Where each phase had to run. A phase without an entry cannot count. */
  readonly environments: Readonly<Partial<Record<Gate, string>>>;
  readonly criteria: string;
  /** Commits of the evaluation code whose answers somebody still trusts. */
  readonly evaluators: readonly string[];
  readonly now: string;
  /** From the trusted review register, outside of the documents being judged. An absent register gives no credit. */
  readonly trustedReviews?: readonly string[];
  /** Digests of candidates, records or evidence sets that count no more. */
  readonly withdrawn?: readonly string[];
}
export interface PhaseState {
  readonly gate: Gate;
  /** What was measured, without any review: the four parts are kept apart on purpose. */
  readonly observed: Readonly<Record<string, RequirementState>>;
  readonly missing: readonly string[];
  readonly review: 'none' | 'unusable' | 'accepted' | 'rejected';
  readonly problems: readonly string[];
  /** This phase and every phase before it hold. */
  readonly complete: boolean;
  readonly record: string | null;
  /** When a complete phase stops being one, because its record or an acceptance of it ends. */
  readonly until: string | null;
}
export interface PhaseReport {
  readonly contract: 'cf.qualification.phases.v1';
  readonly candidate: string;
  readonly project: string;
  readonly criteria: string;
  readonly asked: string;
  readonly reached: Gate | null;
  readonly problems: readonly string[];
  readonly phases: readonly PhaseState[];
  readonly authorizes: false;
}

const forGate = (e: EvidenceRecord): Evidence => ({
  requirement: e.requirement, integration: e.integration, cases: e.cases, good: e.good, source: e.source, producedBy: e.producedBy,
  ...(e.criticalMisses === null ? {} : { criticalMisses: e.criticalMisses }),
});

/** Two windows are two only if they share no time, no cases and no source. */
function windowProblems(evidence: readonly EvidenceRecord[]): string[] {
  const of = (id: string) => evidence.filter((e) => e.requirement === id);
  const found = of('shadow_window_one').flatMap((a) => of('shadow_window_two').flatMap((b) => [
    ...(a.set === b.set ? ['windows_share_their_cases'] : []), ...(a.from < b.until && b.from < a.until ? ['windows_overlap'] : []),
    ...(a.source === b.source ? ['windows_share_their_source'] : []),
  ]));
  return found;
}

export function advance(question: Question, documents: readonly unknown[]): PhaseReport {
  if (!Time.safeParse(question.now).success) throw new RangeError('the time is not a UTC timestamp');
  const { now } = question;
  const gone = new Set(question.withdrawn ?? []);
  const trusted = new Set(question.trustedReviews ?? []);
  const problems = new Set<string>();
  const records = new Map<string, PhaseRecord>();
  for (const document of documents) {
    const parsed = PhaseRecord.safeParse(document);
    if (!parsed.success) { problems.add('unreadable_record'); continue; }
    const id = recordDigest(parsed.data.body);
    // The same record twice is one record with the reviews of both.
    records.set(id, { body: parsed.data.body, reviews: [...(records.get(id)?.reviews ?? []), ...parsed.data.reviews] });
  }
  if (gone.has(question.candidate)) problems.add('candidate_withdrawn');
  if (question.criteria !== CRITERIA) problems.add('criteria_changed');

  const phases: PhaseState[] = [];
  let before: { id: string; accepted: string; until: string } | null = null;
  let open = problems.size === 0;
  for (const [at, gate] of ORDER.entries()) {
    const own = [...records].filter(([, r]) => r.body.gate === gate);
    const kept = own.filter(([id, r]) => !gone.has(id) && !r.body.evidence.some((e) => gone.has(e.set)));
    const why = new Set<string>();
    const [first] = kept;
    if (!first) {
      why.add(own.length ? 'withdrawn' : 'no_record');
      phases.push({ gate, observed: {}, missing: GATES[gate].map((r) => r.id), review: 'none', problems: [...why], complete: false, record: null, until: null });
      [open, before] = [false, null];
      continue;
    }
    if (kept.length > 1) why.add('several_records');
    const [id, { body, reviews }] = kept.length === 1 ? first : sorted(kept)[0]!;
    if (body.candidate !== question.candidate) why.add('other_candidate');
    if (body.project !== question.project) why.add('other_project');
    if (body.environment !== question.environments[gate]) why.add('other_environment');
    if (body.criteria !== CRITERIA) why.add('other_criteria');
    if (!question.evaluators.includes(body.evaluator)) why.add('evaluator_not_trusted');
    if (!(body.validFrom <= now && now < body.validUntil)) why.add('outside_validity');
    if (body.evidence.some((e) => e.until > now)) why.add('evidence_from_the_future');
    if (new Set(body.evidence.map(canonical)).size !== body.evidence.length) why.add('duplicate_evidence');
    for (const problem of windowProblems(body.evidence)) why.add(problem);
    if (at === 0) {
      if (body.after !== null) why.add('first_phase_has_no_predecessor');
    } else if (!before || body.after !== before.id) why.add('predecessor_missing_or_changed');
    else if (body.evidence.some((e) => e.from < before!.accepted)) why.add('began_before_predecessor_was_accepted');

    const known = new Set(GATES[gate].map((r) => r.id));
    if (body.evidence.some((e) => !known.has(e.requirement))) why.add('evidence_for_another_gate');
    const verdict = evaluate(gate, body.evidence.filter((e) => known.has(e.requirement)).map(forGate));
    const missing = Object.entries(verdict.requirements).filter(([, state]) => state === 'not_run').map(([name]) => name);
    for (const state of new Set(Object.values(verdict.requirements))) if (state !== 'met') why.add(`requirement_${state}`);

    const makers = new Set(body.evidence.map((e) => principal(e.producedBy)));
    const fit = reviews.filter((r) => r.record === id && r.reviewerKind === 'human' && !makers.has(principal(r.reviewer))
      && r.reviewedAt <= now && now < r.expiresAt && !body.evidence.some((e) => r.reviewedAt < e.until));
    const acceptances = fit.filter((r) => {
      if (r.decision !== 'accept') return false;
      const approval = reviewDigest(r);
      return trusted.has(approval) && !gone.has(approval);
    });
    // A rejection counts even after it would have expired, and even beside an acceptance.
    const refused = reviews.some((r) => r.record === id && r.decision === 'reject');
    const accepted = acceptances.map((r) => r.reviewedAt).sort();
    const review = refused ? 'rejected' : accepted.length ? 'accepted' : reviews.length ? 'unusable' : 'none';
    if (review !== 'accepted') why.add(`review_${review}`);

    const complete: boolean = open && why.size === 0;
    if (!open) why.add('earlier_phase_open');
    const until: string | null = complete ? [body.validUntil, ...(before ? [before.until] : []), ...acceptances.map((r) => r.expiresAt)].sort()[0]! : null;
    phases.push({ gate, observed: verdict.requirements, missing, review, problems: [...why].sort(), complete, record: id, until });
    [open, before] = [complete, until !== null ? { id, accepted: accepted[0]!, until } : null];
  }
  return {
    contract: 'cf.qualification.phases.v1', candidate: question.candidate, project: question.project, criteria: CRITERIA, asked: now,
    reached: phases.filter((p) => p.complete).at(-1)?.gate ?? null, problems: [...problems].sort(), phases, authorizes: false,
  };
}
