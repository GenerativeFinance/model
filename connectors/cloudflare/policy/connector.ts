/**
 * The ports that Session A's connector asks this session for (model#61, `contracts/v1/ports.ts`), backed by the ledger.
 *
 * A change runs only for a plan of this policy (`documents.ts`) and an operation in `CHANGES` (`state.ts`). A plan of
 * version 2 names every step. Right before a step is sent, its operation, its body and the state it starts from are
 * compared with what was approved. The policy reads both itself: the state from the provider's answer (`watch`) and the
 * body from the request on its way out. It does not rely on what a handler says about them.
 *
 * A plan of version 1 names one state and no body. It is accepted in dev only, until Sessions D and F write version 2.
 *
 * Only types are imported from Session A, so this file also loads in a tree that does not have its contracts.
 */
import { assertAgrees } from "../audit/review.ts";
import { randomUUID } from "node:crypto";
import type {
  Allowed, approvalSubjectDigest, AuditRecord, AuthorizationRequest, BudgetPort, CredentialPort, HandlerAnswer, HandlerScope, HostContext, HostContextInput, JournalPort, Kind as ToolKind,
  Operation as Registered, PendingChange, PolicyPort, Privilege, ProviderRequest, ProviderResponse, RedactorPort, Refused, ReplayPort, ResourceBinding, ToolHandlers,
  ToolInput, ToolName, TransportPort,
} from "../index.ts"; // prettier-ignore
import { cleanText, echoes, type Redaction } from "../audit/redact.ts";
import type { Credentials } from "../identity/credentials.ts";
import { PRINCIPAL, type Principal, type Profile, type References, type Target } from "../identity/profile.ts";
import type { Secret } from "../identity/vault.ts";
import { digest, type Json } from "./canonical.ts";
import { type ChangeRequest, hasSteps, parsePlan, type Plan, type ReadRequest, type StepPlan, type Traffic } from "./documents.ts";
import { type Admission, type Caller, type Ledger, type ReleaseStatus, SETTLE_SECONDS, type StepRow } from "./ledger.ts";
import { isChange, type Kind, type Operation, riskIn, type Rule, RULES } from "./operations.ts";
import { codeOf, Denied, type Reason } from "./reasons.ts";
import { type Env, NAME, seconds } from "./shape.ts";
import { assess } from "../posture/assess.ts";
import { SNAPSHOT } from "../posture/model.ts";
import { unavailable } from "../posture/unavailable.ts";
import { besideOf, bodyDigest, CHANGES, DEPLOYMENT, deploymentBody, entryOf, leftOut, newestOf, outgoingOf, readBack, resourceDigest, SCHEMA_QUERIES, SERVING, servingDigest, servingOf, stateFrom, stateReadOf, trafficOf, UPLOAD, versionRef } from "./state.ts";

/** Session A's kinds that this policy knows. Any other kind is refused. */
export const KIND_OF: Readonly<Partial<Record<ToolKind, Kind>>> = {
  account: "account", zone: "zone", worker: "worker", worker_route: "worker_route", pages_project: "pages_project", d1_database: "d1",
  r2_bucket: "r2", kv_namespace: "kv", queue: "queue", dns_record: "dns_record", zone_ruleset: "ruleset", access_app: "access_app",
  access_policy: "access_policy",
}; // prettier-ignore
const NAME_OF = new Map(Object.entries(KIND_OF).map(([theirs, mine]) => [mine, theirs as ToolKind]));

const SESSION_SECONDS = 900;
/** A running claim outlives the longest call by the time that a lost answer may take. */
const CLAIM_SECONDS = 30 + SETTLE_SECONDS;
const CALLS_PER_REQUEST = 32;
const API = "https://api.cloudflare.com";
/** How long the policy's own look at a resource counts when a release is reserved. */
const SEEN_SECONDS = 120;
/** How old a look may be when a change is sent in the same call. */
const FRESH_SECONDS = 15;
const MAX_ANSWER_BYTES = 8 * 1024 * 1024;
/** Status codes with which the provider refuses a change before it does anything. The same as in Session A's gateway. */
const REFUSED = new Set([400, 401, 403, 404, 405, 409, 410, 412, 413, 415, 422, 429]);

/**
 * The tools that this port can admit at all. A profile still decides per caller and per kind of resource, and every call
 * is authorized on its own, whatever a client was shown.
 */
export const TOOLS_ADMITTED = [
  "cf_capabilities", "cf_verify_identity", "cf_list", "cf_search", "cf_inspect", "cf_worker_source", "cf_metrics", "cf_events", "cf_cost", "cf_health",
  "cf_assess", "cf_plan", "cf_validate", "cf_apply", "cf_deploy", "cf_rollback", "cf_job", "cf_incident",
] as const satisfies readonly ToolName[]; // prettier-ignore

const SCOPE = ["profile_unknown", "profile_conflict", "profile_expired", "principal_denied"];
const WITHDRAWN = ["halted", "epoch_stale", "profile_revoked", "principal_revoked", "clock_moved_backwards", "attempt_unknown"];
/** The caller sees one of Session A's reasons. The exact one is in the audit chain. */
function publicReason(code: Reason): Refused["reason"] {
  if (SCOPE.includes(code)) return "profile_mismatch";
  if (WITHDRAWN.includes(code)) return "scope_revoked";
  if (code === "approval_required") return code;
  if (code.startsWith("approval_") || code.startsWith("plan_") || code === "reviewer_denied") return "approval_mismatch";
  return code === "sensitive_view_denied" ? "capability_missing" : "policy_denied";
}

interface Session {
  readonly caller: Caller;
  readonly project: string;
  readonly environment: Env;
  readonly expires: number;
  readonly resources: string;
}
interface Used {
  readonly handle: string;
  readonly generation: number;
}
/** What the policy itself last saw of one resource: versions as handles, or a digest. */
interface Seen {
  readonly at: number;
  /** The call that read it. */
  readonly by: Open;
  readonly serving: Traffic | null;
  /** Anything but a serving state, as the provider described it. */
  readonly entry: Json;
  /** Which deployment was the newest. */
  readonly newest: string | null;
}
/** One authorized call, from `authorize` to its outcome record. */
interface Open {
  readonly lease: string;
  readonly admission: Admission | null;
  /** Every resource that this call may touch. */
  readonly targets: readonly Target[];
  /** The operations of the change, or of the read. */
  readonly operations: readonly string[];
  /** For a change: the reads that show its state. They use the reader's credential. */
  readonly stateReads: readonly string[];
  readonly zone: string | null;
  readonly secrets: Secret[];
  credential: Used | null;
  /** Set once the attempt is recorded as sent. */
  sent: boolean;
  starting: Promise<void> | null;
  /** The body of the change that is about to be sent, with handles, and the step that it became. */
  /** Changes on their way without a clear answer, and whether the provider refused one. For plans without steps. */
  unclear: number;
  refused: boolean;
  outgoing: { readonly operation: string; readonly digests: readonly string[]; readonly result: string | null } | null;
  step: StepRow | null;
  /** Session A's key and digest for this request, to tell which claim belongs to this call. */
  requestDigest: string | null;
}

export interface AuthorityParts {
  readonly ledger: Ledger;
  readonly references: References;
  readonly credentials: Credentials;
  readonly clock: () => number;
  /** Session A's function. The approval that this policy checked is stated in Session A's terms with it. */
  readonly approvalSubjectDigest: typeof approvalSubjectDigest;
  /** Session A's register. It decides which permission an operation needs; this policy must agree. */
  readonly operations: ReadonlyMap<string, Registered>;
  /**
   * Stored observations and expectations by digest, for `cf_assess`. Without it the tool has no handler. Answers are
   * checked against their digest, their project and their environment, so the store need not be trusted.
   */
  readonly posture?: { readonly get: (contract: "snapshot" | "policy", digest: string) => Promise<unknown> };
}

export class ConnectorAuthority {
  readonly #p: AuthorityParts;
  readonly #sessions = new Map<string, Session>();
  readonly #open = new Map<string, Open>();
  readonly #calls = new WeakMap<AbortSignal, Open>();
  readonly #seen = new Map<string, Seen>();
  readonly #claims = new Map<string, string>();
  readonly #held = new Map<string, { project: string; environment: Env; at: number; calls: number }>();

  constructor(parts: AuthorityParts) {
    assertAgrees(parts.ledger);
    this.#p = parts;
  }

  readonly ports = {
    policy: { authorize: (r, signal) => this.#authorize(r, signal), isCurrent: (c, d) => Promise.resolve(this.#isCurrent(c, d)), beforeChange: (c, d, change) => Promise.resolve(this.#beforeChange(c, d, change)) } satisfies PolicyPort,
    replay: {
      claim: (key, requestDigest) => Promise.resolve().then(() => this.#claim(key, requestDigest)),
      finish: (key, to) => Promise.resolve().then(() => this.#finishClaim(key, to)),
    } satisfies ReplayPort,
    budget: { reserve: (c, n) => Promise.resolve(this.#reserve(c, n)), settle: (r, n) => Promise.resolve().then(() => this.#settle(r.id, n)) } satisfies BudgetPort,
    credentials: { headersFor: (c, need, signal) => this.#headers(c, need, signal) } satisfies CredentialPort,
    redactor: { redact: (data) => Promise.resolve().then(() => this.#redact(data)) } satisfies RedactorPort,
    journal: { append: (r) => Promise.resolve().then(() => this.#append(r)) } satisfies JournalPort,
  };

  readonly tools: ReadonlySet<ToolName> = new Set(TOOLS_ADMITTED);

  /** Jobs are the ledger's own record, so this session answers for them. Session D may wrap this handler. */
  get handlers(): ToolHandlers {
    return this.#p.posture ? { ...this.#handlers, cf_assess: (input, scope) => this.#assess(input, scope) } : this.#handlers;
  }
  readonly #handlers = {
    cf_job: async (input, scope) => {
      const s = this.#session(scope.context);
      const plan = this.#p.ledger.planOfJob(s.project, s.environment, input.jobRef);
      const status = input.action === "stop" ? this.#p.ledger.stopRelease(s.caller, plan) : this.#p.ledger.releaseStatus(plan);
      return { data: jobOf(status, plan) };
    },
  } satisfies ToolHandlers;

  /** Judge a stored snapshot. A partial snapshot gives a partial answer: silence about a section is not good news. */
  async #assess(input: ToolInput<"cf_assess">, scope: HandlerScope): Promise<HandlerAnswer<"cf_assess">> {
    const s = this.#session(scope.context);
    const store = this.#p.posture!;
    const [snapshot, expected] = await Promise.all([store.get("snapshot", input.snapshotDigest), store.get("policy", input.ruleSetDigest)]);
    if (snapshot === null || snapshot === undefined || digest(snapshot as Json) !== input.snapshotDigest) throw new Denied("resource_unknown");
    if (expected === null || expected === undefined || digest(expected as Json) !== input.ruleSetDigest) throw new Denied("resource_unknown");
    const a = assess(this.#p.ledger.permitted(s.caller, s.project, s.environment).profile, this.#p.references, snapshot, expected, this.#p.clock());
    const account = scope.context.resources.find((r) => r.kind === "account")?.ref;
    const order = ["critical", "high", "medium", "low"];
    const findings = [...a.findings].sort((x, y) => order.indexOf(x.severity) - order.indexOf(y.severity) || (x.id < y.id ? -1 : 1)).map((f) => ({
      id: `ref_${f.id.slice(0, 40)}`, ref: f.resource ?? account ?? "", severity: f.severity, confidence: f.confidence,
      evidence: f.evidence.map((e) => `ref_${e.items_digest.slice(0, 40)}`),
      fix: [`${f.rule} ${f.subject}.`, f.remediation.proposal, "Needs approval by a person.", ...f.remediation.prerequisites.map((p) => `First: ${p}`), ...(f.exception.state === "none" ? [] : [`Exception: ${f.exception.state}.`])].join(" "),
      verify: f.verification.join(" "),
    })); // prettier-ignore
    const page = scope.slice(findings, input.page, digest([a.snapshot_digest, a.policy_digest]));
    const gaps = [...a.judgments.filter((j) => j.coverage !== "complete" || j.unknown.length > 0).map((j) => j.rule),
      ...unavailable(SNAPSHOT(snapshot)).flatMap((gap) => gap.rules)].map((rule) => `not_assessed_${rule.replaceAll("-", "_")}`);
    const coverage = { ...page.coverage, complete: page.coverage.complete && gaps.length === 0, gaps: [...new Set([...page.coverage.gaps, ...gaps])].sort() };
    return { data: { findings: [...page.items] }, coverage, revision: a.snapshot_digest };
  }

  /**
   * For the host: `cf_inspect` with the view `deployments`, which Session A has no handler for. The host uses it as
   * `cf_inspect` in the ports of one call to let the policy look at a Worker, before a reservation or after a lost answer.
   */
  readonly look = async (input: ToolInput<"cf_inspect">, scope: HandlerScope): Promise<HandlerAnswer<"cf_inspect">> => {
    const [target] = scope.targets;
    if (target?.kind !== "worker" || input.view !== "deployments") throw new Denied("operation_unregistered");
    const { value } = await scope.gateway.read(SERVING, { target });
    const serving = servingOf(value, (id) => versionRef(target.accountId, target.nativeId, id));
    if (!serving) throw new Denied("observation_missing");
    const items = serving.map(({ version, percent }) => ({ ref: null, label: version, fields: [{ name: "percent", value: percent }] }));
    return { data: { resource: { ref: target.ref, kind: target.kind, label: target.label, revision: target.revision }, view: input.view, fields: [], items, edges: [] } };
  };

  /**
   * The host passes its transport through here. The policy then sees the provider's own answers: which versions serve,
   * and whether a change was taken. Nothing is changed or held back, and nothing is kept but handles and digests.
   */
  watch(transport: TransportPort): TransportPort {
    return {
      integration: transport.integration,
      send: async (request, signal) => {
        const open = this.#calls.get(signal);
        const step = open?.step?.grant.operation === request.operationId ? open.step : null;
        const changes = open?.admission && isChange(open.admission.rule) && this.#p.operations.get(request.operationId)!.mutates;
        if (changes) open!.unclear++;
        const response = await transport.send(request, signal);
        if (!open?.admission) return response;
        if (step) {
          if (REFUSED.has(response.status)) this.#p.ledger.closeStep(open.admission.bound.plan_digest!, step.step, "failed");
          open.step = null;
        }
        if (changes && REFUSED.has(response.status)) {
          open.unclear--;
          open.refused = true;
        }
        if (response.status < 200 || response.status > 299) return response;
        return { ...response, body: this.#read(response, (answer) => {
          if (changes && !failedInside(answer)) open.unclear--;
          this.#answered(open, request, step, answer);
        }) };
      },
    };
  }

  /** Pass the body on, and look at it once it is complete. The reader gets its end only after the policy has looked. */
  async *#read({ body, status, headers }: ProviderResponse, look: (answer: Json) => void): AsyncGenerator<Uint8Array> {
    const fields = new Map(Object.entries(headers).map(([key, value]) => [key.toLowerCase(), value]));
    if (status < 200 || status >= 300 || status === 206 || fields.get("content-type")?.split(";")[0]?.trim().toLowerCase() !== "application/json") {
      yield* body;
      return;
    }
    const parts: Uint8Array[] = [];
    let size = 0;
    for await (const part of body) {
      size += part.length;
      if (size <= MAX_ANSWER_BYTES) parts.push(part);
      yield part;
    }
    if (size > MAX_ANSWER_BYTES) return;
    const length = fields.get("content-length");
    if (length !== undefined && !fields.get("content-encoding") && (!/^\d{1,15}$/.test(length) || Number(length) !== size)) return;
    let answer: unknown;
    try {
      answer = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(Buffer.concat(parts)));
    } catch {
      return; // Session A's gateway refuses it. To the policy it is a look that showed nothing.
    }
    if (typeof answer === "object" && answer !== null && Object.hasOwn(answer, "result") && (answer as { success?: unknown }).success === true) {
      look((answer as { result: Json }).result);
    }
  }

  #answered(open: Open, request: ProviderRequest, step: StepRow | null, result: Json): void {
    const { ledger, clock } = this.#p;
    const { profile, bound } = open.admission!;
    const target = open.targets.find((t) => inside(request.url, this.#p.operations.get(request.operationId)!.path, profile.account.id, open.zone, nativeOf(t)));
    if (target?.type !== "resource") return;
    const { id } = target.resource;
    if (step) {
      // An upload is done when it has a version. A deployment and a setting are done when their state was read back.
      const version = step.grant.operation === UPLOAD && typeof (result as { id?: unknown } | null)?.id === "string" ? versionRef(profile.account.id, id, (result as { id: string }).id) : null;
      if (step.grant.operation === UPLOAD ? version !== null : !readBack(step.grant.operation) && !failedInside(result)) ledger.closeStep(bound.plan_digest!, step.step, "done", version);
      return;
    }
    const serving = request.operationId === SERVING;
    if (!serving && request.operationId !== stateReadOf("update", target.kind)) return;
    const page = new URL(request.url).searchParams;
    if (serving && (![null, "1"].includes(page.get("page")) || page.has("cursor"))) return; // Only the beginning shows what is newest.
    const nothing = { at: clock(), by: open, serving: null, entry: null, newest: null };
    const seen: Seen = serving ? { ...nothing, serving: servingOf(result, (v) => versionRef(profile.account.id, id, v)), newest: newestOf(result) } : { ...nothing, entry: entryOf(result, id) };
    // The serving state and the settings of one Worker are two things, so each has its own place.
    this.#seen.set(`${serving ? "serving" : "resource"}:${target.key}`, seen);
    ledger.settleUnknown(target.key, (plan) => (ledger.stepsOf(plan).some((s) => s.grant.operation === DEPLOYMENT) === serving ? { state: this.#stateIn(plan, target, seen), newest: seen.newest, beside: besideOf(ledger.stepsOf(plan)[0]?.grant.operation ?? "", seen.entry) } : null));
    if (!bound.stepwise || ledger.stateOf(open.admission!.attempt) !== "dispatched") return;
    // A step that leaves the state as it was, such as an upload, cannot be confirmed by looking at the state.
    const last = ledger.stepsOf(bound.plan_digest!).find((s) => s.state === "sent" && s.attempt === open.admission!.attempt && s.grant.before_digest !== s.grant.after_digest);
    if (!last || this.#stateIn(bound.plan_digest!, target, seen) !== last.grant.after_digest) return;
    if (last.beside === besideOf(last.grant.operation, seen.entry)) return ledger.closeStep(bound.plan_digest!, last.step, "done");
    // The wanted state is there, and something else moved with it. The step stays open, and a person has to look.
    ledger.note({ name: bound.project, environment: bound.environment, keepDays: profile.retention.evidence_days }, {
      event: "step_side_effect", outcome: "unknown", reason: "state_changed", actor: bound.principal.id, task: bound.task, operation: last.grant.operation, target: bound.ref, attempt: open.admission!.attempt, plan_digest: bound.plan_digest,
    }, null); // prettier-ignore
  }

  /** Record a refusal that comes before the ledger is asked. */
  #noted<T>(s: Session, work: () => T): T {
    try {
      return work();
    } catch (error) {
      this.#p.ledger.note({ name: s.project, environment: s.environment, keepDays: 1 }, { event: "release_reserved", outcome: "denied", reason: codeOf(error), actor: s.caller.principal.id, task: s.caller.task }, null);
      throw error;
    }
  }

  /** The name of a version in one plan: `$step:n` when that step uploaded it. */
  #nameIn(plan: string): (version: string) => string {
    const steps = this.#p.ledger.stepsOf(plan);
    return (version) => {
      const step = steps.find((s) => s.version === version);
      return step ? `$step:${step.step}` : version;
    };
  }
  /** `operation` is the registered operation of a step, for a plan that is not reserved yet. */
  #stateIn(plan: string, target: Target, seen: Seen, operation?: string): string | null {
    if (seen.serving === null) return resourceDigest(operation ?? this.#p.ledger.stepsOf(plan)[0]?.grant.operation ?? "", seen.entry);
    const name = this.#nameIn(plan);
    return servingDigest(nativeOf(target)!, seen.serving.map((t) => ({ version: name(t.version), percent: t.percent })));
  }

  /**
   * For the host: reserve a release of several resources before its first step. Each approval is a person's own. The
   * policy must have seen every target in the last two minutes, for a Worker through `look`.
   */
  reserveRelease(context: HostContext, parts: readonly { readonly plan: unknown; readonly approvalRef: string }[]): string {
    const { ledger, references, clock } = this.#p;
    const s = this.#session(context);
    const checked = this.#noted(s, () => parts.map(({ plan: raw, approvalRef }) => {
      const plan = parsePlan(raw);
      if (!hasSteps(plan)) throw new Denied("release_mismatch");
      const request: ChangeRequest = {
        contract: "gefi.cloudflare.request.v1", request_id: randomUUID(), profile: s.project, environment: s.environment, operation: plan.operation, kind: plan.kind, ref: plan.ref,
        deadline_ms: 30_000, plan_digest: digest(plan), approval_id: approvalRef, idempotency_key: digest(plan).slice(0, 32),
      }; // prettier-ignore
      return { plan, request };
    }));
    const stateOf = (key: string): string | null => {
      const plan = checked.find((c) => c.plan.resource_key === key)!.plan;
      const place = stateReadOf(plan.operation, plan.kind) === SERVING ? "serving" : "resource";
      const seen = this.#seen.get(`${place}:${key}`);
      if (!seen || seen.at + SEEN_SECONDS <= clock()) return null;
      const target = references.resolve(ledger.permitted(s.caller, s.project, s.environment).profile, plan.ref);
      return this.#stateIn("", target, seen, plan.steps[0]!.operation);
    };
    // Looked up first: the reservation is one transaction, and nothing else may be decided inside it.
    const states = new Map(checked.map((c) => [c.plan.resource_key, stateOf(c.plan.resource_key)]));
    return ledger.reserveRelease(s.caller, s.project, s.environment, checked, (p, ref) => references.resolve(p, ref), (key) => states.get(key) ?? null);
  }

  #claim(key: string, requestDigest: string): ReturnType<Ledger["claim"]> {
    const state = this.#p.ledger.claim(key, requestDigest, CLAIM_SECONDS);
    if (state.state === "new") this.#claims.set(key, requestDigest);
    return state;
  }
  #finishClaim(key: string, to: Parameters<ReplayPort["finish"]>[1]): void {
    const { ledger } = this.#p;
    const mine = this.#claims.get(key);
    const open = [...this.#open.values()].find((o) => o.requestDigest !== null && o.requestDigest === mine);
    // A handler may say that all is well before anyone has seen that. The caller then learns that it is not known.
    if (to.state === "done" && open?.admission && isChange(open.admission.rule) && !this.#achieved(open) && !(sentNothing(to.response) && this.#idle(open.admission))) throw new Denied("attempt_unknown");
    ledger.settleClaim(key, to.state === "released" ? null : (to as { state: "done"; response: Json } | { state: "unknown" }));
    this.#claims.delete(key);
  }

  /** Whether a call did what it was admitted for: something was sent, and all of that is known to be done. */
  #achieved(open: Open): boolean {
    const { ledger } = this.#p;
    const { attempt, bound, earlier } = open.admission!;
    if (earlier) return ledger.stateOf(attempt) === "succeeded";
    const mine = bound.stepwise ? ledger.stepsOf(bound.plan_digest!).filter((s) => s.attempt === attempt) : [];
    return bound.stepwise ? mine.length > 0 && mine.every((s) => s.state === "done") : ledger.stateOf(attempt) === "dispatched" && open.unclear === 0 && !open.refused;
  }

  /** Whether a call has sent nothing at all. */
  #idle({ attempt, bound, earlier }: Admission): boolean {
    const { ledger } = this.#p;
    return ledger.stateOf(attempt) === (earlier ? "cancelled" : "reserved") && !(bound.stepwise && ledger.stepsOf(bound.plan_digest!).some((s) => s.attempt === attempt));
  }

  /**
   * For the host, after it has authenticated the caller: what to pass to Session A's `createHostContext`. The resources
   * come from the signed profile. A context that was not made from this answer is refused.
   */
  contextFor(principal: Principal, task: string, session: string, project: string, environment: Env): HostContextInput {
    const caller: Caller = { principal: PRINCIPAL(principal), task: NAME(task), session: NAME(session) };
    const { profile, rules } = this.#p.ledger.permitted(caller, project, environment);
    const now = this.#p.clock();
    for (const [id, s] of this.#sessions) if (s.expires <= now) this.#sessions.delete(id);
    const expires = Math.min(now + SESSION_SECONDS, seconds(profile.expires_at));
    const id = `lease-${randomUUID().replaceAll("-", "").slice(0, 24)}`;
    const resources = this.#bindings(profile);
    this.#sessions.set(id, { caller, project, environment, expires, resources: digest(resources as unknown as Json) });
    const held = new Set<Privilege>(rules.map((r) => riskIn(r, environment)));
    // Whoever may ask for a change may also plan one. A plan changes nothing.
    if (rules.some(isChange)) held.add("P");
    return {
      principal: { kind: principal.kind, alias: principal.id }, project, assignments: [{ profile: project, env: environment }],
      capabilities: (["R", "S", "P", "D", "H", "X"] as const).filter((r) => held.has(r)), policyRevision: this.#revision(profile),
      lease: { id, fencingToken: this.#p.ledger.status().epoch, expiresAtMs: expires * 1000 },
      vaultBinding: `vault-${digest([project, environment]).slice(0, 24)}`, resources,
    }; // prettier-ignore
  }

  /** Moves with the profile and with every halt, so an older context stops working. */
  #revision(profile: Profile): string {
    return `policy-${digest({ profile: digest(profile), epoch: this.#p.ledger.status().epoch }).slice(0, 40)}`;
  }

  #bindings(profile: Profile): ResourceBinding[] {
    const targets = this.#p.references.all(profile);
    const scope = (alias: string): Target => targets.find((t) => t.type === "scope" && t.alias === alias)!;
    const account = scope(profile.account.alias);
    return targets.flatMap((t): ResourceBinding[] => {
      const kind = NAME_OF.get(t.kind);
      // A zone appears once, as the parent of what is in it.
      if (!kind || (t.type === "resource" && t.kind === "zone")) return [];
      const zone = t.type === "scope" ? (t.kind === "zone" ? t.alias : null) : t.resource.zone;
      const zoneId = zone === null ? null : profile.zones.find((z) => z.alias === zone)!.id;
      return [{
        ref: t.ref, kind, label: t.type === "scope" ? t.alias : t.resource.label, revision: null, profile: profile.project, env: profile.environment,
        parentRef: t === account ? null : t.type === "resource" && zone !== null ? scope(zone).ref : account.ref,
        accountId: profile.account.id, zoneId, nativeId: t.type === "resource" ? t.resource.id : (zoneId ?? profile.account.id),
      }]; // prettier-ignore
    });
  }

  #session(context: HostContext): Session {
    const s = this.#sessions.get(context.lease.id);
    const same =
      s && context.principal.alias === s.caller.principal.id && context.principal.kind === s.caller.principal.kind && context.project === s.project &&
      context.assignments.length === 1 && context.assignments[0]!.profile === s.project && context.assignments[0]!.env === s.environment &&
      this.#p.clock() < s.expires && digest(context.resources as unknown as Json) === s.resources;
    if (!same) throw new Denied("context_not_host_made");
    return s;
  }

  async #authorize(request: AuthorizationRequest, signal?: AbortSignal): Promise<Allowed | Refused> {
    const { ledger, references, credentials } = this.#p;
    const { context } = request;
    let admission: Admission | null = null;
    let recorded = false; // The ledger records what it refuses itself.
    try {
      const s = this.#session(context);
      const wanted = translate(request, context, s);
      recorded = true;
      let profile: Profile;
      let operations: string[] = [];
      let stateReads: string[] = [];
      let approval: Allowed["approval"] = null;
      let zone: string | null = null;
      let targets: Target[] = [];
      if ("local" in wanted) {
        const mine = ledger.permitted(s.caller, s.project, s.environment);
        ({ profile } = mine);
        if (!wanted.local(mine.profile, mine.rules, s)) {
          recorded = false;
          throw new Denied("operation_denied");
        }
        if (wanted.job) {
          recorded = false;
          const plan = ledger.planOfJob(s.project, s.environment, wanted.job); // A foreign job looks like an invented one.
          if (wanted.stops) approval = this.#ownApproval(request, ledger.releaseStatus(plan), s);
        }
      } else {
        const { plan, tool, ...rest } = wanted;
        const common = { contract: "gefi.cloudflare.request.v1", profile: s.project, environment: s.environment, request_id: request.call.input.requestId, deadline_ms: request.call.input.deadlineMs };
        const asked = plan ? ({ ...common, ...rest } as ChangeRequest) : ({ ...common, ...rest, limit: 1, cursor: null } as ReadRequest);
        admission = ledger.admit(s.caller, asked, (p, ref) => references.resolve(p, ref), plan);
        const { rule: general, target } = admission;
        profile = admission.profile;
        targets = [target, ...request.targets.slice(1).map((t) => references.resolve(admission!.profile, t.ref))];
        if (!targets.every((t) => t.kind === target.kind && t.type === target.type)) throw new Denied("operation_unregistered");
        // Some reads have two permissions at the provider. The first operation decides which one is checked now.
        const first = this.#p.operations.get(request.operations.find((id) => [general.permission, general.also].includes(this.#p.operations.get(id)?.permission ?? "")) ?? "");
        const rule: Rule = plan || !first?.permission ? general : { ...general, permission: first.permission };
        if (!plan && (rule.risk === "S") !== (request.privilege === "S")) throw new Denied("operation_denied");
        const mine = plan ? (CHANGES[tool]?.[`${rule.operation}:${rule.kind}`] ?? []) : null;
        // Both sessions must name the same permission. What they do not agree on is left out.
        operations = request.operations.filter((id) => {
          const o = this.#p.operations.get(id);
          return o !== undefined && (mine ? o.audience === "rest" && o.permission === rule.permission && o.mutates && mine.includes(id)
            : (o.audience === "rest" || o.audience === "graphql") && o.permission !== null && [general.permission, general.also].includes(o.permission) && !o.mutates); // prettier-ignore
        });
        if (operations.length === 0) throw new Denied("operation_unregistered");
        const alias = target.type === "scope" ? (target.kind === "zone" ? target.alias : null) : target.resource.zone;
        zone = profile.zones.find((z) => z.alias === alias)?.id ?? null;
        await credentials.select(profile, rule, zone);
        if (plan) {
          const reading = RULES.get(`inspect:${rule.kind}`);
          stateReads = request.operations.filter((id) => {
            const o = this.#p.operations.get(id);
            return o !== undefined && o.audience === "rest" && !o.mutates && o.permission === reading?.permission;
          });
          const { bound } = admission;
          const terms = { privilege: riskIn(rule, s.environment), nonce: digest(bound.approval_digest), expiresAtMs: Math.min(bound.approval_expires!, bound.plan_expires!) * 1000, maxCostUnits: CALLS_PER_REQUEST };
          const subjectDigest = this.#p.approvalSubjectDigest(request.subject!, [...operations, ...stateReads], terms);
          approval = { ref: bound.approval_id!, approver: bound.reviewer!, ...terms, subjectDigest };
        }
      }
      const revision = this.#revision(profile);
      if (revision !== context.policyRevision) {
        recorded = false;
        throw new Denied("epoch_stale");
      }
      const ref = `authz-${randomUUID()}`;
      const open: Open = { lease: context.lease.id, admission, targets, operations, stateReads, zone, secrets: [], credential: null, sent: false, starting: null, unclear: 0, refused: false, outgoing: null, step: null, requestDigest: null };
      this.#open.set(ref, open);
      if (signal) this.#calls.set(signal, open);
      const maxCostUnits = admission ? CALLS_PER_REQUEST : 0; // A local tool sends nothing.
      return { decision: "allow", policyRevision: revision, authorizationRef: ref, operations: [...operations, ...stateReads], expiresAtMs: context.lease.expiresAtMs, maxCostUnits, approval };
    } catch (error) {
      const code = codeOf(error);
      if (admission && !admission.earlier) ledger.finish(admission.attempt, "cancelled", { reason: code });
      else if (!recorded) ledger.refuse(null, code);
      return { decision: "deny", policyRevision: context.policyRevision, reason: publicReason(code) };
    }
  }

  /** Stopping needs no new approval: it only ends the one that the caller already has. */
  #ownApproval(request: AuthorizationRequest, status: ReleaseStatus, s: Session): Allowed["approval"] {
    const part = status.parts.find((p) => p.principal.id === s.caller.principal.id && p.principal.kind === s.caller.principal.kind);
    if (!part || status.state !== "open") throw new Denied("release_stopped");
    const terms = { privilege: request.privilege, nonce: digest(part.approval_digest), expiresAtMs: part.expires * 1000, maxCostUnits: 0 };
    return { ref: part.approval_id, approver: part.reviewer, ...terms, subjectDigest: this.#p.approvalSubjectDigest(request.subject!, [], terms) };
  }

  #isCurrent(context: HostContext, decision: Allowed): boolean {
    try {
      const s = this.#session(context);
      const open = this.#open.get(decision.authorizationRef);
      if (!open || open.lease !== context.lease.id) return false;
      return this.#may(open, s, context.policyRevision);
    } catch {
      return false;
    }
  }

  #may(open: Open, s: Session, revision: string): boolean {
    const { ledger } = this.#p;
    // A repeated change runs nothing again. Its caller may only be told what became of it.
    if (open.admission?.earlier) return !ledger.status().halted && this.#revision(ledger.permitted(s.caller, s.project, s.environment).profile) === revision;
    if (open.admission) return ledger.stillAuthorized(open.admission.attempt, open.sent ? open.credential!.handle : null, open.credential?.generation) === null;
    return this.#revision(ledger.permitted(s.caller, s.project, s.environment).profile) === revision;
  }

  /** The last question before a change is sent. The first yes is recorded as sent, before the provider is called. */
  #beforeChange(context: HostContext, decision: Allowed, change: PendingChange): boolean {
    const { ledger } = this.#p;
    const open = this.#open.get(decision.authorizationRef);
    const admission = open?.admission;
    try {
      const s = this.#session(context);
      // A repetition never has a credential, so it ends here as well.
      if (!open || !admission || open.lease !== context.lease.id || !open.credential) return false;
      const { attempt, bound, target } = admission;
      if (!isChange(admission.rule) || !open.operations.includes(change.operationId) || change.target.ref !== target.ref) return false;
      const { handle, generation } = open.credential;
      if (bound.stepwise) this.#sendStep(open, change);
      else if (!open.sent) {
        this.#unambiguous(open, change);
        ledger.dispatch(attempt, generation, handle, change.observedDigest);
        open.sent = true;
      }
      // The same comparison again for every further request of a change without steps.
      if ((!bound.stepwise && change.observedDigest !== bound.before_digest) || ledger.stillAuthorized(attempt, handle, generation) !== null) return false;
      const project = { name: s.project, environment: s.environment, keepDays: admission.profile.retention.evidence_days };
      ledger.note(project, {
        event: "connector_change", outcome: "allowed", actor: s.caller.principal.id, task: s.caller.task, operation: change.operationId, target: target.ref,
        attempt, plan_digest: bound.plan_digest, approval_id: bound.approval_id, reviewer: bound.reviewer,
      }, { operation: change.operationId, target: target.ref, observed: change.observedDigest, body: [...(open.outgoing?.digests ?? [])] }); // prettier-ignore
      return true;
    } catch (error) {
      if (admission) {
        const { bound, attempt, profile } = admission;
        ledger.note({ name: bound.project, environment: bound.environment, keepDays: profile.retention.evidence_days }, {
          event: "connector_change", outcome: "denied", reason: codeOf(error), actor: bound.principal.id, task: bound.task, operation: change.operationId, target: bound.ref,
          attempt, plan_digest: bound.plan_digest, approval_id: bound.approval_id, reviewer: bound.reviewer,
        }, { operation: change.operationId, observed: change.observedDigest, body: [...(open.outgoing?.digests ?? [])] }); // prettier-ignore
      }
      return false;
    }
  }

  /** A plan without steps trusts the handler's digest, but not its silence about what a change of settings leaves out. */
  #unambiguous(open: Open, { operationId }: PendingChange): void {
    if (operationId === DEPLOYMENT || !readBack(operationId)) return;
    const seen = this.#seen.get(`resource:${open.admission!.target.key}`);
    if (!seen || seen.by !== open || seen.at + FRESH_SECONDS <= this.#p.clock()) throw new Denied("observation_missing");
    this.#mentionsAll(open.admission!, operationId, seen.entry);
  }
  /** Refuse an update that says nothing about a setting next to the ones it changes. The record names what it left out. */
  #mentionsAll({ attempt, bound, profile }: Admission, operation: string, entry: Json): void {
    const missing = leftOut(operation, entry);
    if (missing.length === 0) return;
    this.#p.ledger.note({ name: bound.project, environment: bound.environment, keepDays: profile.retention.evidence_days }, {
      event: "update_ambiguous", outcome: "denied", reason: "operation_denied", actor: bound.principal.id, task: bound.task, operation, target: bound.ref, attempt, plan_digest: bound.plan_digest,
    }, { left_out: missing }); // prettier-ignore
    throw new Denied("operation_denied");
  }

  /** Compare one step with its grant and record it as sent. Every difference throws, and nothing is sent then. */
  #sendStep(open: Open, change: PendingChange): void {
    const { ledger } = this.#p;
    const { attempt, bound, target, rule } = open.admission!;
    const place = `${stateReadOf(rule.operation, target.kind) === SERVING ? "serving" : "resource"}:${target.key}`;
    const seen = this.#seen.get(place);
    if (!seen || seen.by !== open || seen.at + FRESH_SECONDS <= this.#p.clock()) throw new Denied("observation_missing");
    const observed = this.#stateIn(bound.plan_digest!, target, seen);
    // A handler may name an uploaded version by its handle or by its step. Anything else is another state.
    const plain = seen.serving === null ? observed : servingDigest(nativeOf(target)!, seen.serving);
    if (observed === null || ![observed, plain].includes(change.observedDigest)) throw new Denied("state_changed");
    const { outgoing } = open;
    open.outgoing = null;
    if (outgoing?.operation !== change.operationId) throw new Denied("step_mismatch");
    this.#mentionsAll(open.admission!, change.operationId, seen.entry);
    open.step = ledger.sendStep(attempt, open.credential!.generation, open.credential!.handle, { operation: change.operationId, observed, bodies: outgoing.digests, result: outgoing.result, newest: seen.newest, beside: besideOf(change.operationId, seen.entry) });
    open.sent = true;
    this.#seen.delete(place); // What was seen is over from here on.
  }

  /** The credential for one request. A read is recorded as sent before its credential leaves this module. */
  async #headers(context: HostContext, need: Parameters<CredentialPort["headersFor"]>[1], signal?: AbortSignal): Promise<Readonly<Record<string, string>>> {
    const { ledger, credentials } = this.#p;
    this.#session(context);
    const { request, permission } = need;
    const ruleFor = (o: Open): Rule | undefined => {
      if (o.lease !== context.lease.id || !o.admission || o.admission.earlier) return undefined;
      const { rule } = o.admission;
      const found = o.operations.includes(request.operationId) ? rule : o.stateReads.includes(request.operationId) ? RULES.get(`inspect:${rule.kind}`) : undefined;
      return found && [found.permission, found.also].includes(permission) ? { ...found, permission } : undefined;
    };
    // Session A passes one signal through a whole call, so parallel calls are never mixed up.
    const called = signal && this.#calls.get(signal);
    const open = [...this.#open.values()].find((o) => (called === undefined || o === called) && ruleFor(o) !== undefined);
    if (!open?.admission) throw new Denied("operation_denied");
    const rule = ruleFor(open)!;
    const { attempt, profile, bound } = open.admission;
    const change = isChange(open.admission.rule);
    const stateRead = change && !isChange(rule);
    const operation = this.#p.operations.get(request.operationId)!;
    const target = open.targets.find((t) =>
      request.audience === "graphql" ? asksOnlyFor(request, profile.account.id, open.zone, nativeOf(t)) : inside(request.url, operation.path, profile.account.id, open.zone, nativeOf(t)));
    if (request.method !== operation.method || request.audience !== operation.audience || !target) throw new Denied("resource_unknown");
    // A query is no part of the approved body. The only one that a change may have makes a missing binding an error.
    if (change && !stateRead && !["", ...(request.operationId === UPLOAD ? ["?bindings_inherit=strict"] : [])].includes(new URL(request.url).search)) throw new Denied("step_mismatch");
    if (change && !stateRead) open.outgoing = { operation: request.operationId, ...this.#bodyOf(request, bound.plan_digest!, profile.account.id, target) };
    // A read has no body, apart from the queries above and those of a schema.
    else if (request.body !== null && request.audience !== "graphql" && !SCHEMA_QUERIES.has(Buffer.from(request.body).toString("utf8"))) throw new Denied("operation_denied");
    const lease = await credentials.lease(profile, rule, open.zone, stateRead ? undefined : open.credential?.generation);
    try {
      // The first credential stands for the attempt. A read with two permissions uses the same one for both.
      if (!stateRead) open.credential ??= { handle: lease.handle, generation: lease.generation };
      if (!change) {
        open.starting ??= Promise.resolve().then(() => {
          ledger.dispatch(attempt, lease.generation, lease.handle, null);
          open.sent = true;
        });
        await open.starting;
      }
      // A change is recorded as sent in `beforeChange`, which comes after this and sees its state.
      const why = ledger.stillAuthorized(attempt, open.sent ? open.credential!.handle : null, open.credential?.generation);
      if (why) throw new Denied(why);
      open.secrets.push(lease.secret); // Kept until the outcome, to look for it in the answer.
      return { authorization: lease.secret.use((raw) => `Bearer ${raw}`) };
    } catch (error) {
      lease.secret.destroy();
      throw error;
    }
  }

  /** What is on its way out, from its bytes. A deployment is put in the names of the plan. */
  #bodyOf(request: ProviderRequest, plan: string, account: string, target: Target): { digests: readonly string[]; result: string | null } {
    const name = this.#nameIn(plan);
    if (request.operationId === DEPLOYMENT) {
      const traffic = request.body && trafficOf(request.body, (v) => name(versionRef(account, nativeOf(target)!, v)));
      return traffic ? { digests: [bodyDigest(deploymentBody(traffic))], result: servingDigest(nativeOf(target)!, traffic) } : { digests: [], result: null };
    }
    const out = outgoingOf(request.body, request.headers["content-type"]);
    if (out === null) throw new Denied("step_mismatch");
    return { digests: out.digests, result: readBack(request.operationId) ? (stateFrom(request.operationId, out.value) ?? "unclear") : null };
  }

  #reserve(context: HostContext, calls: number): { id: string } | null {
    const s = this.#session(context);
    try {
      const at = this.#p.ledger.holdCalls(s.project, s.environment, calls);
      const id = `hold-${randomUUID()}`;
      this.#held.set(id, { project: s.project, environment: s.environment, at, calls });
      return { id };
    } catch (error) {
      if (codeOf(error) === "budget_exhausted") return null;
      throw error;
    }
  }

  #settle(id: string, used: number): void {
    const held = this.#held.get(id);
    if (!held) throw new Denied("attempt_unknown");
    this.#held.delete(id); // First, so that one hold is never returned twice.
    if (used < held.calls) this.#p.ledger.returnCalls(held.project, held.environment, held.at, held.calls - used);
  }

  /** Session A has already cut the answer down to its schema. What is left to do is its text. */
  #redact(data: Json): Json {
    // The port does not say which call this is, so the credentials of every open call are looked for.
    for (const o of this.#open.values()) for (const secret of o.secrets) if (echoes(secret, data)) throw new Denied("integrity_failed");
    const count: Redaction = { dropped: 0, shortened: 0, screened: 0, unowned_links: 0 };
    const walk = (value: Json): Json => {
      if (typeof value === "string") return cleanText(value, 1000, count);
      if (Array.isArray(value)) return value.map((v: Json) => walk(v));
      if (typeof value !== "object" || value === null) return value;
      return Object.fromEntries(Object.entries(value).map(([key, inner]) => [key, walk(inner as Json)]));
    };
    return walk(data);
  }

  /** Session A writes one record before the first request and one at the end. The last one also closes the attempt. */
  #append(record: AuditRecord): { auditId: string } {
    const { ledger } = this.#p;
    const open = record.authorizationRef === null ? undefined : this.#open.get(record.authorizationRef);
    const s = open ? this.#sessions.get(open.lease) : undefined;
    const attempt = open?.admission?.attempt ?? null;
    const repeated = open?.admission?.earlier != null;
    if (open && record.phase === "decision") open.requestDigest = record.requestDigest;
    let done = record.outcome === "ok" || record.outcome === "partial";
    if (record.phase === "outcome" && record.authorizationRef !== null) {
      if (open?.admission && isChange(open.admission.rule) && !this.#achieved(open)) done = false;
      this.#open.delete(record.authorizationRef);
      open?.secrets.forEach((secret) => secret.destroy());
      if (attempt !== null && !repeated) {
        if (ledger.stateOf(attempt) === "reserved") ledger.finish(attempt, "cancelled", done ? {} : { reason: "internal" });
        else ledger.finish(attempt, done ? "succeeded" : record.outcome === "unknown_effect" || open!.unclear > 0 ? "unknown" : "failed", done ? {} : { reason: "internal" });
        if (open!.admission!.bound.stepwise && ledger.stateOf(attempt) === "unknown") done = false;
      }
    }
    const project = s ? { name: s.project, environment: s.environment, keepDays: open?.admission?.profile.retention.evidence_days ?? 1 } : null;
    const outcome = record.phase === "decision" ? "allowed" : done ? "succeeded" : record.decision === "deny" ? "denied" : attempt !== null && ledger.stateOf(attempt) === "cancelled" ? "cancelled" : record.outcome === "unknown_effect" || record.outcome === "ok" || record.outcome === "partial" ? "unknown" : "failed";
    const id = ledger.note(project, {
      event: `connector_${record.phase}`, outcome, actor: record.actor, task: s?.caller.task ?? null, operation: record.tool,
      target: record.targets.length === 1 ? record.targets[0]! : null, attempt, plan_digest: record.planDigest, approval_id: open?.admission?.bound.approval_id ?? null, request_digest: record.requestDigest,
      response_digest: record.responseDigest,
    }, record as unknown as Json); // prettier-ignore
    return { auditId: `audit-${id.slice(0, 40)}` };
  }
}

/** A list of statements answers for each of them, and the envelope says yes although one has failed. */
const failedInside = (result: Json): boolean => Array.isArray(result) && result.some((r: Json) => typeof r === "object" && r !== null && (r as { success?: Json }).success === false);
/** The one honest answer of a change that sent nothing: a rollback that names its blockers. */
function sentNothing(response: Json): boolean {
  const { restoredVersion, blockers } = ((response as { data?: Json } | null)?.data ?? {}) as { restoredVersion?: Json; blockers?: Json };
  return restoredVersion === null && Array.isArray(blockers) && blockers.length > 0;
}
const nativeOf = (t: Target): string | null => (t.type === "resource" ? t.resource.id : null);

type JobState = "queued" | "running" | "succeeded" | "failed" | "stopped" | "unknown";
/** A release as Session A's `cf_job` shows it: this caller's plan, step by step. */
function jobOf(status: ReleaseStatus, plan: string): { state: JobState; steps: { name: string; state: JobState }[]; verificationRef: null; unresolved: string[] } {
  const { steps } = status.parts.find((p) => p.plan_digest === plan)!;
  const over = status.state !== "open" || status.reason !== null;
  const stateOf = ({ state }: StepRow): JobState => (state === "pending" ? (over ? "stopped" : "queued") : state === "sent" ? "running" : state === "done" ? "succeeded" : state);
  const all = steps.map((s) => ({ name: s.grant.operation.replaceAll(".", "_"), state: stateOf(s) }));
  const has = (state: JobState): boolean => all.some((s) => s.state === state);
  const state = has("unknown") ? "unknown" : has("failed") ? "failed" : all.every((s) => s.state === "succeeded") ? "succeeded" : over ? "stopped" : has("succeeded") || has("running") ? "running" : "queued";
  const unresolved = [...(has("unknown") ? ["step_unknown"] : []), ...(status.state === "held" ? ["repair_required"] : []), ...(status.reason === null ? [] : [status.reason])];
  return { state, steps: all, verificationRef: null, unresolved };
}

/** Session A's tool call in the terms of this policy. */
type Wanted =
  | ({ readonly operation: Operation; readonly kind: Kind; readonly ref: string; readonly tool: string } & (
      | { readonly plan: null }
      | { readonly plan: Plan; readonly plan_digest: string; readonly approval_id: string; readonly idempotency_key: string }
    ))
  /** A call that reaches no provider, and who may make it. `stops` names the job that it ends. */
  | { readonly local: (profile: Profile, rules: readonly Rule[], s: Session) => boolean; readonly job?: string; readonly stops?: true };

const PLANNED: Readonly<Record<string, readonly Operation[]>> = {
  create: ["create"], update: ["update"], configure: ["update"], deploy: ["deploy"], rollback: ["rollback"], migrate: ["migrate"], rotateSecret: ["rotate_secret"], retire: ["retire"],
  remediate: ["update"],
}; // prettier-ignore

function translate({ call, targets, subject, privilege, plan: stored }: AuthorizationRequest, context: HostContext, s: { environment: Env }): Wanted {
  if (call.tool === "cf_apply" || call.tool === "cf_deploy" || call.tool === "cf_rollback") {
    const plan = parsePlan(stored);
    const { input } = call;
    if (!CHANGES[call.tool]![`${plan.operation}:${plan.kind}`]) throw new Denied("operation_unregistered");
    if (call.tool === "cf_deploy" && call.input.bundleDigest !== plan.artifact_digest) throw new Denied("plan_mismatch");
    if (!hasSteps(plan) && (s.environment !== "dev" || call.tool === "cf_rollback")) throw new Denied("steps_invalid");
    if (call.tool === "cf_rollback" && call.input.versionRef !== (plan as StepPlan).version_ref) throw new Denied("plan_mismatch");
    return {
      operation: plan.operation, kind: plan.kind, ref: plan.ref, tool: call.tool, plan, plan_digest: input.planDigest, approval_id: input.approvalRef,
      idempotency_key: digest(input.idempotencyKey).slice(0, 32),
    }; // prettier-ignore
  }
  const mayChange = (_p: Profile, rules: readonly Rule[]): boolean => rules.some(isChange);
  if (call.tool === "cf_job") {
    return call.input.action === "status" ? { local: () => true, job: call.input.jobRef } : { local: mayChange, job: call.input.jobRef, stops: true };
  }
  if (subject === null && privilege === "P") {
    switch (call.tool) {
      case "cf_plan": {
        const { action } = call.input;
        const kind = KIND_OF[targets[0]!.kind];
        // For a new resource the target is its parent, so only the operation can be compared.
        return { local: (_p, rules) => rules.some((r) => PLANNED[action]?.includes(r.operation) && (action === "create" || r.kind === kind)) };
      }
      case "cf_validate": {
        const about = stored as { readonly project?: unknown; readonly environment?: unknown } | null;
        return { local: (_p, rules, me) => rules.some(isChange) && about?.project === me.project && about.environment === me.environment };
      }
      case "cf_incident":
        return { local: mayChange };
      default:
        throw new Denied("operation_unregistered");
    }
  }
  // Submitting an incident writes to GitHub, which this policy does not cover.
  if (subject !== null || !["R", "S"].includes(privilege)) throw new Denied("operation_unregistered");
  const read = { tool: call.tool, plan: null };
  const kindOf = (kind: ToolKind): Kind => {
    const mine = Object.hasOwn(KIND_OF, kind) ? KIND_OF[kind] : undefined;
    if (!mine) throw new Denied("operation_unregistered");
    return mine;
  };
  const account = (): string => context.resources.find((r) => r.kind === "account")?.ref ?? "";
  const on = (operation: Operation): Wanted => ({ ...read, operation, kind: kindOf(targets[0]!.kind), ref: targets[0]!.ref });
  switch (call.tool) {
    case "cf_capabilities":
    case "cf_search":
      return { local: () => true };
    case "cf_assess": // A stored snapshot of this project. Which snapshot it is, only the handler can check.
      return { local: (p, _rules, me) => p.principals.some((x) => x.id === me.caller.principal.id && x.sensitive) };
    case "cf_verify_identity":
      return { ...read, operation: "verify_identity", kind: "account", ref: account() };
    case "cf_cost":
      return on("read_cost");
    case "cf_metrics":
      return on(call.input.metric === "security" ? "read_events" : "metrics");
    case "cf_health":
      return on("health");
    case "cf_events":
      return on("read_events");
    case "cf_list":
      // Without a parent it is the account. A profile has exactly one.
      return { ...read, operation: "list", kind: kindOf(call.input.kind), ref: targets[0]?.ref ?? account() };
    case "cf_inspect": {
      const [target] = targets;
      const kind = kindOf(target!.kind);
      const { view } = call.input;
      const operation = kind === "d1" && (view === "schema" || view === "migrations") ? "inspect_schema" : kind === "kv" && view === "keys" ? "inspect_keys" : "inspect";
      return { ...read, operation, kind, ref: target!.ref };
    }
    case "cf_worker_source":
      return { ...read, operation: "read_source", kind: "worker", ref: targets[0]!.ref };
    default:
      throw new Denied("operation_unregistered");
  }
}

/** A GraphQL query names its account and its resource only in its body, so that is where the policy looks. */
export function asksOnlyFor(request: ProviderRequest, account: string, zone: string | null, id: string | null): boolean {
  if (request.url !== `${API}/client/v4/graphql` || request.body === null) return false;
  let body: unknown;
  try {
    body = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(request.body));
  } catch {
    return false;
  }
  if (typeof body !== "object" || body === null) return false;
  const { query, variables } = body as { query?: unknown; variables?: Record<string, unknown> };
  if (typeof query !== "string" || typeof variables !== "object" || variables === null || Object.keys(body as object).length !== 2) return false;
  // One query on one account or zone, with every value in a variable: a quote in the text would be a value of its own.
  const scopes = query.match(/\b(?:accounts|zones)\b/g) ?? [];
  // Three argument lists are those of the query, of its scope and of one dataset. A second dataset could be unfiltered.
  if (/["#&@]|\.\.\.|\b(?:mutation|subscription)\b/.test(query) || (query.match(/\(/g) ?? []).length !== 3 || scopes.length !== 1 || (query.match(/\bviewer\b/g) ?? []).length !== 1) return false;
  const zoned = scopes[0] === "zones";
  if (!query.includes(zoned ? "zones(filter: { zoneTag: $tag })" : "accounts(filter: { accountTag: $tag })") || variables["tag"] !== (zoned ? zone : account)) return false;
  if (zoned) return zone !== null && id === null;
  // In an account every dataset must be cut down to the one resource.
  const name = ["scriptName", "databaseId"].find((n) => variables[n] !== undefined);
  return name !== undefined && id !== null && variables[name] === id && query.includes(`filter: { ${name}: $${name},`);
}

/** Whether a URL is this operation's own path at Cloudflare's API, for this project's account, zone and resource. */
export function inside(raw: string, path: string, account: string, zone: string | null, id: string | null): boolean {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return false;
  }
  if (url.origin !== API || url.username || url.password || url.hash || /%2f|%5c|%2e|\\/i.test(url.pathname)) return false;
  const [have, want] = [url.pathname.split("/"), `/client/v4${path}`.split("/")];
  // The first variable part after account and zone is the resource itself. Others name something below it.
  const own = want.findIndex((part) => part.startsWith("{") && part !== "{account_id}" && part !== "{zone_id}");
  return have.length === want.length && want.every((part, i) => {
    if (part === "{account_id}") return have[i] === account;
    if (part === "{zone_id}") return have[i] === zone;
    if (i === own && id !== null) return have[i] === id;
    return part.startsWith("{") ? have[i] !== "" : have[i] === part;
  });
}
