/**
 * The ports that Session A's connector asks this session for (model#61, `contracts/v1/ports.ts`), backed by the ledger.
 *
 * A change runs only for a plan of this policy (`documents.ts`) and an operation in `CHANGES`. Its state is compared
 * right before it is sent. What the handler sends is recorded as a digest, but whether it carries out the plan is the
 * handler's responsibility: this policy cannot tell that from the body.
 *
 * Only types are imported from Session A, so this file also loads in a tree that does not have its contracts.
 */
import { randomUUID } from "node:crypto";
import type {
  Allowed, approvalSubjectDigest, AuditRecord, AuthorizationRequest, BudgetPort, CredentialPort, HostContext, HostContextInput, JournalPort, Kind as ToolKind,
  Operation as Registered, PendingChange, PolicyPort, Privilege, RedactorPort, Refused, ReplayPort, ResourceBinding,
} from "../index.ts"; // prettier-ignore
import { cleanText, echoes, type Redaction } from "../audit/redact.ts";
import type { Credentials } from "../identity/credentials.ts";
import { PRINCIPAL, type Principal, type Profile, type References, type Target } from "../identity/profile.ts";
import type { Secret } from "../identity/vault.ts";
import { digest, type Json } from "./canonical.ts";
import { type ChangeRequest, parsePlan, type Plan, type ReadRequest } from "./documents.ts";
import { type Admission, type Caller, type Ledger, SETTLE_SECONDS } from "./ledger.ts";
import { isChange, type Kind, type Operation, riskIn, type Rule, RULES } from "./operations.ts";
import { codeOf, Denied, type Reason } from "./reasons.ts";
import { type Env, NAME, seconds } from "./shape.ts";

/** Session A's kinds that this policy knows. Any other kind is refused. */
export const KIND_OF: Readonly<Partial<Record<ToolKind, Kind>>> = {
  account: "account", zone: "zone", worker: "worker", worker_route: "worker_route", pages_project: "pages_project", d1_database: "d1",
  r2_bucket: "r2", kv_namespace: "kv", queue: "queue", dns_record: "dns_record", zone_ruleset: "ruleset", access_app: "access_app",
  access_policy: "access_policy",
}; // prettier-ignore
const NAME_OF = new Map(Object.entries(KIND_OF).map(([theirs, mine]) => [mine, theirs as ToolKind]));

/**
 * The registered operations that carry out each kind of change, by tool. One permission covers several operations, so
 * the permission alone would let an approved deployment delete the Worker.
 *
 * Left out: `create`, because its target does not exist yet, and `cf_rollback`, because a plan does not name the
 * version, so the reviewer would not have seen it.
 */
export const CHANGES: Readonly<Partial<Record<string, Readonly<Record<string, readonly string[]>>>>> = {
  cf_deploy: { "deploy:worker": ["workers.versions.create", "workers.deployments.create"] },
  cf_apply: {
    "update:worker": ["workers.settings.edit"], "rotate_secret:worker": ["workers.secrets.put"], "update:queue": ["queues.edit"],
    "update:kv": ["kv.namespaces.update"], "migrate:d1": ["d1.query.write"], "update:worker_route": ["workers.routes.update"],
    "update:dns_record": ["dns.records.edit"], "update:ruleset": ["zones.rulesets.update"], "update:access_app": ["access.apps.update"],
    "update:access_policy": ["access.policies.update"], "retire:dns_record": ["dns.records.delete"], "retire:worker_route": ["workers.routes.delete"],
    "retire:worker": ["workers.scripts.delete"], "retire:d1": ["d1.databases.delete"], "retire:r2": ["r2.buckets.delete"],
    "retire:kv": ["kv.namespaces.delete"], "retire:queue": ["queues.delete"],
  },
}; // prettier-ignore

const SESSION_SECONDS = 900;
/** A running claim outlives the longest call by the time that a lost answer may take. */
const CLAIM_SECONDS = 30 + SETTLE_SECONDS;
const CALLS_PER_REQUEST = 32;
const API = "https://api.cloudflare.com";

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
/** One authorized call, from `authorize` to its outcome record. */
interface Open {
  readonly lease: string;
  readonly admission: Admission | null;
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
}

export class ConnectorAuthority {
  readonly #p: AuthorityParts;
  readonly #sessions = new Map<string, Session>();
  readonly #open = new Map<string, Open>();
  readonly #held = new Map<string, { project: string; environment: Env; at: number; calls: number }>();

  constructor(parts: AuthorityParts) {
    this.#p = parts;
  }

  readonly ports = {
    policy: { authorize: (r) => this.#authorize(r), isCurrent: (c, d) => Promise.resolve(this.#isCurrent(c, d)), beforeChange: (c, d, change) => Promise.resolve(this.#beforeChange(c, d, change)) } satisfies PolicyPort,
    replay: {
      claim: (key, requestDigest) => Promise.resolve().then(() => this.#p.ledger.claim(key, requestDigest, CLAIM_SECONDS)),
      finish: (key, to) => Promise.resolve().then(() => this.#p.ledger.settleClaim(key, to.state === "released" ? null : (to as { state: "done"; response: Json } | { state: "unknown" }))),
    } satisfies ReplayPort,
    budget: { reserve: (c, n) => Promise.resolve(this.#reserve(c, n)), settle: (r, n) => Promise.resolve().then(() => this.#settle(r.id, n)) } satisfies BudgetPort,
    credentials: { headersFor: (c, need) => this.#headers(c, need) } satisfies CredentialPort,
    redactor: { redact: (data) => Promise.resolve().then(() => this.#redact(data)) } satisfies RedactorPort,
    journal: { append: (r) => Promise.resolve().then(() => this.#append(r)) } satisfies JournalPort,
  };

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
    const held = new Set(rules.map((r) => riskIn(r, environment)));
    return {
      principal: { kind: principal.kind, alias: principal.id }, project, assignments: [{ profile: project, env: environment }],
      capabilities: (["R", "S", "D", "H", "X"] as const).filter((r) => held.has(r)) satisfies Privilege[], policyRevision: this.#revision(profile),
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

  async #authorize(request: AuthorizationRequest): Promise<Allowed | Refused> {
    const { ledger, references, credentials } = this.#p;
    const { context } = request;
    let admission: Admission | null = null;
    let recorded = false; // The ledger records what it refuses itself.
    try {
      const s = this.#session(context);
      const wanted = translate(request, context);
      recorded = true;
      let profile: Profile;
      let operations: string[] = [];
      let stateReads: string[] = [];
      let approval: Allowed["approval"] = null;
      let zone: string | null = null;
      if (wanted === "local") ({ profile } = ledger.permitted(s.caller, s.project, s.environment));
      else {
        const { plan, tool, ...rest } = wanted;
        const common = { contract: "gefi.cloudflare.request.v1", profile: s.project, environment: s.environment, request_id: request.call.input.requestId, deadline_ms: request.call.input.deadlineMs };
        const asked = plan ? ({ ...common, ...rest } as ChangeRequest) : ({ ...common, ...rest, limit: 1, cursor: null } as ReadRequest);
        admission = ledger.admit(s.caller, asked, (p, ref) => references.resolve(p, ref), plan);
        const { rule, target } = admission;
        profile = admission.profile;
        if (!plan && (rule.risk === "S") !== (request.privilege === "S")) throw new Denied("operation_denied");
        const mine = plan ? (CHANGES[tool]?.[`${rule.operation}:${rule.kind}`] ?? []) : null;
        // Both sessions must name the same permission. What they do not agree on is left out.
        operations = request.operations.filter((id) => {
          const o = this.#p.operations.get(id);
          return o !== undefined && o.audience === "rest" && o.permission === rule.permission && (mine ? o.mutates && mine.includes(id) : !o.mutates);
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
      if (revision !== context.policyRevision) throw new Denied("epoch_stale");
      const ref = `authz-${randomUUID()}`;
      this.#open.set(ref, { lease: context.lease.id, admission, operations, stateReads, zone, secrets: [], credential: null, sent: false, starting: null });
      const maxCostUnits = admission ? CALLS_PER_REQUEST : 0;
      return { decision: "allow", policyRevision: revision, authorizationRef: ref, operations: [...operations, ...stateReads], expiresAtMs: context.lease.expiresAtMs, maxCostUnits, approval };
    } catch (error) {
      const code = codeOf(error);
      if (admission && !admission.earlier) ledger.finish(admission.attempt, "cancelled", { reason: code });
      else if (!recorded) ledger.refuse(null, code);
      return { decision: "deny", policyRevision: context.policyRevision, reason: publicReason(code) };
    }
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
    try {
      const s = this.#session(context);
      const open = this.#open.get(decision.authorizationRef);
      const admission = open?.admission;
      // A repetition never has a credential, so it ends here as well.
      if (!open || !admission || open.lease !== context.lease.id || !open.credential) return false;
      const { attempt, bound, target } = admission;
      if (!isChange(admission.rule) || !open.operations.includes(change.operationId) || change.target.ref !== target.ref) return false;
      const { handle, generation } = open.credential;
      if (!open.sent) {
        ledger.dispatch(attempt, generation, handle, change.observedDigest);
        open.sent = true;
      }
      // The same comparison again for every further step of one change.
      if (change.observedDigest !== bound.before_digest || ledger.stillAuthorized(attempt, handle, generation) !== null) return false;
      const project = { name: s.project, environment: s.environment, keepDays: admission.profile.retention.evidence_days };
      ledger.note(project, {
        event: "connector_change", outcome: "allowed", actor: s.caller.principal.id, task: s.caller.task, operation: change.operationId, target: target.ref,
        attempt, plan_digest: bound.plan_digest, approval_id: bound.approval_id, reviewer: bound.reviewer,
      }, { operation: change.operationId, target: target.ref, observed: change.observedDigest, body: change.bodyDigest }); // prettier-ignore
      return true;
    } catch {
      return false;
    }
  }

  /** The credential for one request. A read is recorded as sent before its credential leaves this module. */
  async #headers(context: HostContext, need: Parameters<CredentialPort["headersFor"]>[1]): Promise<Readonly<Record<string, string>>> {
    const { ledger, credentials } = this.#p;
    this.#session(context);
    const { request, permission } = need;
    const ruleFor = (o: Open): Rule | undefined => {
      if (o.lease !== context.lease.id || !o.admission || o.admission.earlier) return undefined;
      const { rule } = o.admission;
      const found = o.operations.includes(request.operationId) ? rule : o.stateReads.includes(request.operationId) ? RULES.get(`inspect:${rule.kind}`) : undefined;
      return found?.permission === permission ? found : undefined;
    };
    const open = [...this.#open.values()].find((o) => ruleFor(o) !== undefined);
    if (!open?.admission) throw new Denied("operation_denied");
    const rule = ruleFor(open)!;
    const { attempt, profile, target } = open.admission;
    const change = isChange(open.admission.rule);
    const stateRead = change && rule !== open.admission.rule;
    const operation = this.#p.operations.get(request.operationId)!;
    if (request.method !== operation.method || request.audience !== "rest" || !inside(request.url, operation.path, profile.account.id, open.zone, target.type === "resource" ? target.resource.id : null))
      throw new Denied("resource_unknown");
    const lease = await credentials.lease(profile, rule, open.zone, stateRead ? undefined : open.credential?.generation);
    try {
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
    const done = record.outcome === "ok" || record.outcome === "partial";
    if (record.phase === "outcome" && record.authorizationRef !== null) {
      this.#open.delete(record.authorizationRef);
      open?.secrets.forEach((secret) => secret.destroy());
      if (attempt !== null && !repeated) {
        if (ledger.stateOf(attempt) === "reserved") ledger.finish(attempt, "cancelled", done ? {} : { reason: "internal" });
        else ledger.finish(attempt, done ? "succeeded" : record.outcome === "unknown_effect" ? "unknown" : "failed", done ? {} : { reason: "internal" });
      }
    }
    const project = s ? { name: s.project, environment: s.environment, keepDays: open?.admission?.profile.retention.evidence_days ?? 1 } : null;
    const outcome = record.phase === "decision" ? "allowed" : done ? "succeeded" : record.decision === "deny" ? "denied" : record.outcome === "unknown_effect" ? "unknown" : "failed";
    const id = ledger.note(project, {
      event: `connector_${record.phase}`, outcome, actor: record.actor, task: s?.caller.task ?? null, operation: record.tool,
      target: record.targets.length === 1 ? record.targets[0]! : null, attempt, plan_digest: record.planDigest, approval_id: open?.admission?.bound.approval_id ?? null, request_digest: record.requestDigest,
      response_digest: record.responseDigest,
    }, record as unknown as Json); // prettier-ignore
    return { auditId: `audit-${id.slice(0, 40)}` };
  }
}

/** Session A's tool call in the terms of this policy. */
type Wanted = { readonly operation: Operation; readonly kind: Kind; readonly ref: string; readonly tool: string } & (
  | { readonly plan: null }
  | { readonly plan: Plan; readonly plan_digest: string; readonly approval_id: string; readonly idempotency_key: string }
);
function translate({ call, targets, subject, privilege, plan: stored }: AuthorizationRequest, context: HostContext): Wanted | "local" {
  if (call.tool === "cf_apply" || call.tool === "cf_deploy") {
    const plan = parsePlan(stored);
    const { input } = call;
    if (!CHANGES[call.tool]![`${plan.operation}:${plan.kind}`]) throw new Denied("operation_unregistered");
    if (call.tool === "cf_deploy" && call.input.bundleDigest !== plan.artifact_digest) throw new Denied("plan_mismatch");
    return {
      operation: plan.operation, kind: plan.kind, ref: plan.ref, tool: call.tool, plan, plan_digest: input.planDigest, approval_id: input.approvalRef,
      idempotency_key: digest(input.idempotencyKey).slice(0, 32),
    }; // prettier-ignore
  }
  if (subject !== null || !["R", "S"].includes(privilege)) throw new Denied("operation_unregistered");
  const read = { tool: call.tool, plan: null };
  const kindOf = (kind: ToolKind): Kind => {
    const mine = Object.hasOwn(KIND_OF, kind) ? KIND_OF[kind] : undefined;
    if (!mine) throw new Denied("operation_unregistered");
    return mine;
  };
  switch (call.tool) {
    case "cf_capabilities":
    case "cf_search":
      return "local";
    case "cf_list": {
      // Without a parent it is the account. A profile has exactly one.
      const ref = targets[0]?.ref ?? context.resources.find((r) => r.kind === "account")?.ref;
      return { ...read, operation: "list", kind: kindOf(call.input.kind), ref: ref ?? "" };
    }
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
