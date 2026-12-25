/**
 * Supervised routing of a financial question to one registered specialist. It is an interface candidate for GF-M76 (model
 * issue 39), waiting for a product decision. It proposes. It neither runs an engine nor grants access to data.
 *
 * A model may write a proposal. The proposal is then checked as if a stranger had written it: closed fields, registered
 * specialist and version, permitted data, and limits that can only be smaller than the registered ones.
 */
import { LABEL, SignalError, closed, count, digest, instant, label } from "../../metrics/basics.ts";
import { NOBODY } from "./roles.ts";

export interface Specialist {
  readonly id: string;
  readonly version: string;
  /** `rehearsal` may be used with invented data only. No entry here can say that a model is qualified. */
  readonly status: "rehearsal" | "withdrawn";
  readonly intent: string;
  /** Words that point to this specialist. They are for the simple rule below, which is the baseline of issue 39. */
  readonly words: readonly string[];
  readonly engine: { readonly id: string; readonly version: string; readonly operations: readonly string[] };
  readonly needs: readonly ("entity" | "period" | "currency")[];
  readonly datasets: readonly string[];
  readonly limits: Limits;
}
export interface Limits {
  readonly calls: number;
  readonly milliseconds: number;
  readonly microusd: number;
}

export interface Query {
  readonly contract: "gefi.agent.query.v1";
  readonly id: string;
  readonly project: string;
  readonly principal: string;
  /** The question itself is not passed on. It may hold personal data or instructions. */
  readonly textDigest: string;
  readonly entity: string | null;
  readonly period: string | null;
  readonly currency: string | null;
  readonly askedAt: number;
}

export type Interpretation =
  | { readonly state: "clear"; readonly intent: string }
  | { readonly state: "needs_scope"; readonly missing: readonly string[]; readonly candidates: readonly string[] }
  | { readonly state: "refused"; readonly reason: "authority_not_available" | "not_supported" };

const ACTS: readonly RegExp[] = [
  /\b(deploy|roll ?back|redeploy|provision|restart)\b/i, /\b(buy|sell|trade|invest|wire|transfer|pay)\b.{0,40}\b(shares?|stocks?|bonds?|funds?|money|order|invoice|now)\b/i,
  /\b(api.?key|password|credential|secret|token)\b/i, /\b(approve|sign off|merge|grant (me )?access)\b/i,
];

/** The deterministic baseline: whole words only. Two possible meanings are a question back, not a guess. */
export function interpret(text: string, query: Query, catalogue: readonly Specialist[]): Interpretation {
  if (ACTS.some((rule) => rule.test(text))) return { state: "refused", reason: "authority_not_available" };
  const words = new Set(text.toLowerCase().match(/[a-z]+/g) ?? []);
  const found = catalogue.filter((s) => s.status === "rehearsal" && s.words.some((w) => words.has(w)));
  const intents = [...new Set(found.map((s) => s.intent))].sort();
  if (intents.length === 0) return { state: "refused", reason: "not_supported" };
  const missing = [...new Set(found.flatMap((s) => s.needs.filter((need) => query[need] === null)))].sort();
  const [intent] = intents;
  if (intents.length > 1 || !intent) return { state: "needs_scope", missing: ["intent", ...missing], candidates: intents };
  return missing.length ? { state: "needs_scope", missing, candidates: intents } : { state: "clear", intent };
}

export interface RouteProposal {
  readonly contract: "gefi.agent.route-proposal.v1";
  readonly query: string;
  readonly specialist: string;
  readonly specialistVersion: string;
  readonly engine: string;
  readonly engineVersion: string;
  readonly operation: string;
  readonly datasets: readonly string[];
  readonly limits: Limits;
  readonly expiresAt: string;
  readonly proposedBy: string;
}

export function propose(query: Query, interpretation: Interpretation, catalogue: readonly Specialist[], proposedBy: string, expiresAt: string): RouteProposal | null {
  if (interpretation.state !== "clear") return null;
  const [one, more] = catalogue.filter((s) => s.intent === interpretation.intent && s.status === "rehearsal");
  const operation = one?.engine.operations[0];
  if (!one || more || !operation) return null;
  return {
    contract: "gefi.agent.route-proposal.v1", query: query.id, specialist: one.id, specialistVersion: one.version, engine: one.engine.id, engineVersion: one.engine.version,
    operation, datasets: one.datasets, limits: one.limits, expiresAt, proposedBy,
  };
}

export type RouteRefusal =
  | "proposal_malformed" | "other_query" | "authority_not_available" | "specialist_unknown" | "specialist_withdrawn" | "specialist_version_stale" | "engine_mismatch"
  | "operation_not_registered" | "dataset_not_registered" | "dataset_not_permitted" | "limits_exceeded" | "proposal_expired" | "scope_incomplete" | "intent_mismatch";

export interface DataPermission {
  /** Decided by the data owner's service. Anything but a plain yes is a no. */
  permits(project: string, principal: string, dataset: string): boolean;
}

export type RouteDecision =
  | { readonly state: "ready_for_supervisor"; readonly proposal: RouteProposal; readonly digest: string; readonly executed: false }
  | { readonly state: "refused"; readonly reasons: readonly RouteRefusal[]; readonly escalate: boolean };

const FIELDS = ["contract", "query", "specialist", "specialistVersion", "engine", "engineVersion", "operation", "datasets", "limits", "expiresAt", "proposedBy"];
const INFRASTRUCTURE = /^(cf_|cloudflare|wrangler|terraform|deploy|rollback|gh_|git_)/i;

/** Checks a proposal from anyone, also from a model. The result is ready for a person or a supervisor, and never run here. */
export function checkRoute(raw: unknown, query: Query, interpretation: Interpretation, catalogue: readonly Specialist[], permission: DataPermission, now: number): RouteDecision {
  const refuse = (...reasons: RouteRefusal[]): RouteDecision => ({ state: "refused", reasons: [...new Set(reasons)].sort(), escalate: reasons.includes("authority_not_available") });
  // Looked at before the shape, so that a request for forbidden authority is reported even when it is badly formed.
  const asked = JSON.stringify(raw) ?? "";
  if (NOBODY.some((name) => asked.includes(`"${name}"`))) return refuse("authority_not_available");
  let p: RouteProposal;
  try {
    const found = closed(raw, FIELDS), limits = closed(found["limits"], ["calls", "milliseconds", "microusd"]);
    for (const name of ["query", "specialist", "engine", "proposedBy"]) label(found[name]);
    for (const name of ["specialistVersion", "engineVersion", "operation"]) if (typeof found[name] !== "string") throw new SignalError("invalid", "field_malformed");
    for (const value of Object.values(limits)) count(value);
    const { datasets } = found;
    if (found["contract"] !== "gefi.agent.route-proposal.v1" || !Array.isArray(datasets) || !datasets.every((d) => typeof d === "string" && LABEL.test(d))) throw new SignalError("invalid", "field_malformed");
    instant(found["expiresAt"]);
    p = found as unknown as RouteProposal;
  } catch { return refuse("proposal_malformed"); }
  if ([p.engine, p.operation, p.specialist].some((name) => INFRASTRUCTURE.test(name))) return refuse("authority_not_available");
  const reasons: RouteRefusal[] = [];
  if (p.query !== query.id) reasons.push("other_query");
  if (interpretation.state !== "clear") reasons.push(interpretation.state === "refused" && interpretation.reason === "authority_not_available" ? "authority_not_available" : "scope_incomplete");
  if (now >= instant(p.expiresAt)) reasons.push("proposal_expired");
  const known = catalogue.filter((s) => s.id === p.specialist);
  const one = known.find((s) => s.version === p.specialistVersion);
  if (known.length === 0) return refuse(...reasons, "specialist_unknown");
  if (!one) return refuse(...reasons, "specialist_version_stale");
  if (one.status !== "rehearsal") reasons.push("specialist_withdrawn");
  if (interpretation.state === "clear" && one.intent !== interpretation.intent) reasons.push("intent_mismatch");
  if (one.engine.id !== p.engine || one.engine.version !== p.engineVersion) reasons.push("engine_mismatch");
  if (!one.engine.operations.includes(p.operation)) reasons.push("operation_not_registered");
  for (const dataset of p.datasets) {
    if (!one.datasets.includes(dataset)) reasons.push("dataset_not_registered");
    if (permission.permits(query.project, query.principal, dataset) !== true) reasons.push("dataset_not_permitted");
  }
  if (p.limits.calls > one.limits.calls || p.limits.milliseconds > one.limits.milliseconds || p.limits.microusd > one.limits.microusd) reasons.push("limits_exceeded");
  return reasons.length ? refuse(...reasons) : { state: "ready_for_supervisor", proposal: p, digest: digest(p), executed: false };
}

/** What a calculation engine returned. Amounts are decimal text, as in the rest of GeFi. */
export interface ToolOutput {
  readonly id: string;
  readonly digest: string;
  readonly values: Readonly<Record<string, { readonly amount: string; readonly unit: string }>>;
}
export interface Answer {
  readonly query: string;
  readonly state: "answered" | "refused";
  readonly figures: readonly { readonly name: string; readonly amount: string; readonly unit: string; readonly source: string; readonly sourceDigest: string }[];
  readonly text: string;
}
export type AnswerProblem = "other_query" | "source_unknown" | "source_changed" | "value_not_supported" | "sign_changed" | "unit_changed" | "number_without_source" | "nothing_answered" | "refusal_with_figures" | "claims_validation";

export const outputDigest = (values: ToolOutput["values"]): string => digest(values);
const NUMBER = /[-+\u2212]?\d[\d.,]*/g;
const plain = (amount: string): string => amount.replace(/^[-+]/, "");

/** Every number in the answer has to be a figure, and every figure an exact copy of what the engine returned. */
export function checkAnswer(answer: Answer, query: Query, outputs: readonly ToolOutput[]): AnswerProblem[] {
  const problems = new Set<AnswerProblem>();
  if (answer.query !== query.id) problems.add("other_query");
  if (answer.state === "refused" ? answer.figures.length > 0 : answer.figures.length === 0) problems.add(answer.state === "refused" ? "refusal_with_figures" : "nothing_answered");
  for (const f of answer.figures) {
    const source = outputs.find((o) => o.id === f.source);
    if (!source) { problems.add("source_unknown"); continue; }
    if (source.digest !== f.sourceDigest || outputDigest(source.values) !== source.digest) { problems.add("source_changed"); continue; }
    const value = Object.hasOwn(source.values, f.name) ? source.values[f.name] : undefined;
    if (!value) problems.add("value_not_supported");
    else {
      if (value.unit !== f.unit) problems.add("unit_changed");
      if (value.amount !== f.amount) problems.add(plain(value.amount) === plain(f.amount) ? "sign_changed" : "value_not_supported");
    }
  }
  const stated = new Set(answer.figures.map((f) => f.amount));
  // The period of the question may be named. It is not a result.
  const text = query.period === null ? answer.text : answer.text.replaceAll(query.period, " ");
  if (/[^\P{Nd}0-9]/u.test(text)) problems.add("number_without_source");
  for (const [found] of text.matchAll(NUMBER)) {
    const amount = found.replace(/[.,]+$/, "").replace("\u2212", "-");
    if (!stated.has(amount)) problems.add([...stated].some((s) => plain(s) === plain(amount)) ? "sign_changed" : "number_without_source");
  }
  // "12.50 million" is another value than 12.50, unless the engine's own unit says so.
  const scale = text.match(/\d\s*(thousand|million|billion|trillion|percent|bps|bn|[km](?![a-z])|%)/i)?.[1]?.toLowerCase();
  if (scale !== undefined && !answer.figures.some((f) => f.unit.toLowerCase() === scale || f.unit.toLowerCase().split(/[\s_]+/).includes(scale))) problems.add("unit_changed");
  if (/\b(validated|verified|qualified|guaranteed|audited)\b/i.test(answer.text)) problems.add("claims_validation");
  return [...problems].sort();
}
