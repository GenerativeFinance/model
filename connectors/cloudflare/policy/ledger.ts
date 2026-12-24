/**
 * The authority's own state: profiles, approvals, attempts, budgets, withdrawals, halt, epoch and the audit chains.
 *
 * Every decision and its audit event commit in one SQLite transaction. If the event cannot be written, nothing is
 * allowed. The file, not this process, holds what was used up, so a restart or a second process resets nothing.
 *
 * Halt, epoch and release follow the authority ledger of PR 86, which the operations of PR 90 drive.
 */
import { randomUUID } from "node:crypto";
import { closeSync, existsSync, openSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { BLANK, type AuditEvent, HOST, Journal, JOURNAL_SCHEMA } from "../audit/journal.ts";
import { assertDisjoint, parseProfile, type Principal, type Profile, type Target } from "../identity/profile.ts";
import { canonical, digest, type Json, sha256 } from "./canonical.ts";
import { type Approval, type ChangeRequest, isChangeRequest, parseApproval, type Plan, type Request } from "./documents.ts";
import type { Keyring } from "./keyring.ts";
import { isChange, phaseIn, type Rule, RULES } from "./operations.ts";
import { codeOf, Denied, type Reason } from "./reasons.ts";
import { closed, DIGEST, type Env, int, oneOf, seconds, text } from "./shape.ts";

const SCHEMA = `
CREATE TABLE control (one INTEGER PRIMARY KEY CHECK (one = 1), epoch INTEGER NOT NULL, halted INTEGER NOT NULL, halt_seq INTEGER NOT NULL, last_time INTEGER NOT NULL) STRICT;
INSERT INTO control VALUES (1, 1, 1, 1, 0);
CREATE TABLE profiles (project TEXT NOT NULL, environment TEXT NOT NULL, version INTEGER NOT NULL, digest TEXT NOT NULL, body TEXT NOT NULL, issuer TEXT NOT NULL, epoch INTEGER NOT NULL, PRIMARY KEY (project, environment)) STRICT;
CREATE TRIGGER profiles_forward BEFORE UPDATE ON profiles WHEN NEW.version < OLD.version OR (NEW.version = OLD.version AND NEW.digest != OLD.digest) BEGIN SELECT RAISE(ABORT, 'no way back'); END;
CREATE TRIGGER profiles_no_delete BEFORE DELETE ON profiles BEGIN SELECT RAISE(ABORT, 'no way back'); END;
CREATE TABLE approvals (project TEXT NOT NULL, approval_id TEXT NOT NULL, nonce TEXT NOT NULL UNIQUE, digest TEXT NOT NULL UNIQUE, body TEXT NOT NULL, reviewer TEXT NOT NULL, used_by TEXT UNIQUE, PRIMARY KEY (project, approval_id)) STRICT;
CREATE TRIGGER approvals_single_use BEFORE UPDATE ON approvals WHEN OLD.used_by IS NOT NULL OR NEW.body != OLD.body OR NEW.nonce != OLD.nonce BEGIN SELECT RAISE(ABORT, 'single use'); END;
CREATE TRIGGER approvals_no_delete BEFORE DELETE ON approvals BEGIN SELECT RAISE(ABORT, 'single use'); END;
CREATE TABLE attempts (attempt TEXT PRIMARY KEY, project TEXT NOT NULL, environment TEXT NOT NULL, principal TEXT NOT NULL, change INTEGER NOT NULL, resource_key TEXT NOT NULL, idempotency_key TEXT, request_digest TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('reserved','dispatched','unknown','succeeded','failed','cancelled','withheld')), reason TEXT, reserved INTEGER NOT NULL, lease_until INTEGER NOT NULL, bound TEXT NOT NULL, UNIQUE (project, environment, principal, idempotency_key)) STRICT;
CREATE UNIQUE INDEX one_open_change ON attempts (resource_key) WHERE change = 1 AND state IN ('reserved','dispatched','unknown');
CREATE TRIGGER attempts_terminal BEFORE UPDATE ON attempts WHEN OLD.state IN ('succeeded','failed','cancelled','withheld') BEGIN SELECT RAISE(ABORT, 'terminal'); END;
CREATE TABLE usage (project TEXT NOT NULL, environment TEXT NOT NULL, day INTEGER NOT NULL, calls INTEGER NOT NULL, cost INTEGER NOT NULL, unbudgeted INTEGER NOT NULL, PRIMARY KEY (project, environment, day)) STRICT;
CREATE TABLE claims (key TEXT PRIMARY KEY, request_digest TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('running','done','unknown')), until INTEGER NOT NULL, response TEXT) STRICT;
CREATE TRIGGER claims_final BEFORE UPDATE ON claims WHEN OLD.state != 'running' OR NEW.request_digest != OLD.request_digest BEGIN SELECT RAISE(ABORT, 'final'); END;
CREATE TRIGGER claims_kept BEFORE DELETE ON claims WHEN OLD.state != 'running' BEGIN SELECT RAISE(ABORT, 'final'); END;
CREATE TABLE withdrawals (node TEXT NOT NULL, identity TEXT NOT NULL, PRIMARY KEY (node, identity)) STRICT;
CREATE TRIGGER withdrawals_no_update BEFORE UPDATE ON withdrawals BEGIN SELECT RAISE(ABORT, 'final'); END;
CREATE TRIGGER withdrawals_no_delete BEFORE DELETE ON withdrawals BEGIN SELECT RAISE(ABORT, 'final'); END;
${JOURNAL_SCHEMA}`;

/** Refusals that no project budget pays for are recorded up to this number a day, then only counted. */
const MAX_UNBUDGETED_EVENTS = 10_000;
/** After a lost answer the provider may still apply a change. Nobody looks at the result before this time is over. */
export const SETTLE_SECONDS = 60;
export const NODES = ["profile", "approval", "principal", "credential"] as const;
export type Node = (typeof NODES)[number];

const WITHDRAWAL = closed({ contract: oneOf("gefi.cloudflare.withdrawal.v1"), node: oneOf(...NODES), identity: text(/^[a-z0-9:/#-]{1,256}$/) });
const RESOLUTION = closed({ contract: oneOf("gefi.cloudflare.resolution.v1"), attempt: text(/^[0-9a-f-]{36}$/), finding: oneOf("applied", "not_applied") });
const RELEASE = closed({ contract: oneOf("gefi.cloudflare.halt-release.v1"), halt_seq: int(1, Number.MAX_SAFE_INTEGER) });

/** What an attempt was admitted for. It holds references and digests only. */
export interface Bound {
  readonly project: string;
  readonly environment: Env;
  readonly principal: Principal;
  readonly task: string;
  readonly profile_digest: string;
  readonly epoch: number;
  readonly admitted_at: number;
  readonly operation: string;
  readonly kind: string;
  readonly ref: string;
  readonly request_digest: string;
  readonly plan_digest: string | null;
  readonly plan_expires: number | null;
  readonly before_digest: string | null;
  readonly desired_digest: string | null;
  readonly approval_id: string | null;
  readonly approval_digest: string | null;
  readonly approval_expires: number | null;
  readonly reviewer: string | null;
}
export interface Admission {
  readonly attempt: string;
  readonly profile: Profile;
  readonly rule: Rule;
  readonly target: Target;
  readonly bound: Bound;
  /** Set when this exact change was already tried. Its recorded state is the answer; nothing runs again. */
  readonly earlier: { readonly state: string; readonly reason: string | null } | null;
}
export interface Caller {
  readonly principal: Principal;
  readonly task: string;
  readonly session: string;
}
export type Final = "succeeded" | "failed" | "unknown" | "cancelled" | "withheld";

type Draft = { -readonly [K in keyof AuditEvent]: AuditEvent[K] } & { chain: string; budget: { project: string; environment: Env } | null };

export class Ledger {
  readonly path: string;
  readonly journal: Journal;
  readonly #db: DatabaseSync;
  readonly keyring: Keyring;
  readonly #clock: () => number;

  constructor(path: string, keyring: Keyring, clock: () => number) {
    this.path = path;
    this.keyring = keyring;
    this.#clock = clock;
    if (path !== ":memory:" && !existsSync(path)) closeSync(openSync(path, "wx", 0o600));
    this.#db = new DatabaseSync(path, { timeout: 10_000, enableForeignKeyConstraints: true });
    this.#db.exec("PRAGMA synchronous=FULL; PRAGMA trusted_schema=OFF;");
    this.journal = new Journal(this.#db);
    try {
      this.#db.exec("BEGIN IMMEDIATE");
      if (this.#db.prepare("SELECT count(*) AS n FROM sqlite_master").get()?.n === 0) this.#db.exec(SCHEMA);
      this.#db.exec("COMMIT");
      if (objects(this.#db) !== expectedObjects()) throw new Denied("integrity_failed");
      for (const chain of this.journal.chains()) this.journal.verify(chain);
    } catch (error) {
      this.#db.close();
      throw error instanceof Denied ? error : new Denied("integrity_failed");
    }
  }

  close(): void {
    this.#db.close();
  }

  /** One audited decision. A refusal undoes every change and leaves only its event and its cost of one call. */
  #decide<T>(event: string, work: (draft: Draft, now: number) => T, options: { whileHalted?: boolean } = {}): T {
    const draft: Draft = { ...BLANK, event, outcome: "allowed", chain: HOST, budget: null };
    this.#db.exec("BEGIN IMMEDIATE");
    try {
      const control = this.status();
      const now = Math.max(this.#clock(), control.last_time);
      this.#db.exec("SAVEPOINT work");
      try {
        if (this.#clock() < control.last_time && !options.whileHalted) throw new Denied("clock_moved_backwards");
        this.#db.prepare("UPDATE control SET last_time = ?").run(now);
        if (control.halted && !options.whileHalted) throw new Denied("halted");
        const result = work(draft, now);
        this.#append(draft, now);
        this.#db.exec("COMMIT");
        return result;
      } catch (error) {
        if (!(error instanceof Denied)) throw error;
        this.#db.exec("ROLLBACK TO work");
        draft.outcome = "denied";
        draft.reason = error.code;
        if (this.#mayRecord(draft, now)) this.#append(draft, now);
        this.#db.exec("COMMIT");
        throw error;
      }
    } catch (error) {
      if (this.#db.isTransaction) this.#db.exec("ROLLBACK");
      throw error;
    }
  }

  #append(draft: Draft, now: number): void {
    const { chain, budget: _, ...event } = draft;
    this.journal.append(chain, now, this.status().epoch, event);
  }

  /** Refusals cost the project a call. The rest is capped, or refused requests could fill the disk. */
  #mayRecord(draft: Draft, now: number): boolean {
    const { project, environment } = draft.budget ?? { project: HOST, environment: "dev" as const };
    if (draft.budget && draft.reason !== "budget_exhausted") {
      this.#use(project, environment, now, 1, 0);
      return true;
    }
    this.#use(project, environment, now, 0, 0);
    const row = this.#db
      .prepare("UPDATE usage SET unbudgeted = unbudgeted + 1 WHERE project = ? AND environment = ? AND day = ? RETURNING unbudgeted")
      .get(project, environment, day(now));
    return Number(row?.unbudgeted) <= MAX_UNBUDGETED_EVENTS;
  }

  #use(project: string, environment: Env, now: number, calls: number, cost: number): void {
    this.#db
      .prepare("INSERT INTO usage VALUES (?, ?, ?, ?, ?, 0) ON CONFLICT DO UPDATE SET calls = calls + excluded.calls, cost = max(0, cost + excluded.cost)")
      .run(project, environment, day(now), calls, Math.max(0, cost));
    if (cost < 0) this.#db.prepare("UPDATE usage SET cost = max(0, cost + ?) WHERE project = ? AND environment = ? AND day = ?").run(cost, project, environment, day(now));
  }

  usage(project: string, environment: Env, now = this.#clock()): { calls: number; cost: number; unbudgeted: number } {
    const row = this.#db.prepare("SELECT calls, cost, unbudgeted FROM usage WHERE project = ? AND environment = ? AND day = ?").get(project, environment, day(now));
    return { calls: Number(row?.calls ?? 0), cost: Number(row?.cost ?? 0), unbudgeted: Number(row?.unbudgeted ?? 0) };
  }

  // Authority operations. Each takes a signed document, except those that can only take permission away.

  /** Make a signed profile current. After a halt every profile must be activated again. */
  activateProfile(envelope: unknown): string {
    return this.#decide("profile_activated", (draft, now) => {
      const { actor, body } = this.keyring.verify(envelope, "issuer");
      draft.actor = actor;
      const profile = parseProfile(body, actor);
      const id = digest(profile);
      Object.assign(draft, { chain: profile.project, environment: profile.environment, profile_digest: id });
      if (this.withdrawn("profile", id)) throw new Denied("profile_revoked");
      inTime(profile, now);
      const known = this.#db.prepare("SELECT version, digest FROM profiles WHERE project = ? AND environment = ?").get(profile.project, profile.environment);
      if (known && (Number(known.version) > profile.version || (Number(known.version) === profile.version && known.digest !== id))) throw new Denied("profile_conflict");
      // Compared with every profile ever stored, also inactive ones, so ownership never moves silently.
      for (const row of this.#db.prepare("SELECT body FROM profiles").all()) assertDisjoint(profile, JSON.parse(String(row.body)) as Profile);
      this.#db
        .prepare("INSERT INTO profiles VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET version = excluded.version, digest = excluded.digest, body = excluded.body, issuer = excluded.issuer, epoch = excluded.epoch")
        .run(profile.project, profile.environment, profile.version, id, canonical(profile), actor, this.status().epoch);
      return id;
    });
  }

  /** Store one reviewer's approval. It must match the live profile. It is compared with the plan when it is used. */
  recordApproval(envelope: unknown): string {
    return this.#decide("approval_recorded", (draft, now) => {
      const { actor, body } = this.keyring.verify(envelope, "reviewer");
      draft.actor = draft.reviewer = actor;
      const a = parseApproval(body);
      const id = digest(a);
      const profile = this.#live(a.project, a.environment, now);
      Object.assign(draft, { chain: a.project, environment: a.environment, approval_id: a.approval_id, plan_digest: a.plan_digest, profile_digest: digest(profile), task: a.task });
      if (!profile.reviewers.includes(actor) || a.principal.id === actor) throw new Denied("reviewer_denied");
      if (a.profile_digest !== digest(profile)) throw new Denied("approval_mismatch");
      if (a.policy_epoch !== this.status().epoch) throw new Denied("epoch_stale");
      if (this.withdrawn("approval", id)) throw new Denied("approval_revoked");
      if (now < seconds(a.issued_at) || now >= seconds(a.expires_at)) throw new Denied("approval_expired");
      if (this.#db.prepare("SELECT 1 FROM approvals WHERE (project = ? AND approval_id = ?) OR nonce = ? OR digest = ?").get(a.project, a.approval_id, a.nonce, id))
        throw new Denied("approval_conflict");
      this.#db.prepare("INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?, NULL)").run(a.project, a.approval_id, a.nonce, id, canonical(a), actor);
      return id;
    });
  }

  /** Withdraw for good, with an operator's signature. Works during a halt, and also for something not yet seen. */
  withdraw(envelope: unknown): void {
    this.#decide("withdrawn", (draft) => {
      const { actor, body } = this.keyring.verify(envelope, "operator");
      draft.actor = actor;
      const { node, identity } = WITHDRAWAL(body);
      this.#block(node, identity);
    }, { whileHalted: true });
  }

  /** Check a withdrawal without applying it, so that the register can be written first. */
  checkWithdrawal(envelope: unknown): { node: Node; identity: string } {
    const item = WITHDRAWAL(this.keyring.verify(envelope, "operator").body);
    checkIdentity(item.node, item.identity);
    return item;
  }

  /** Withdraw again after a restore. Unsigned, like the halt: it can only take permission away. */
  block(items: readonly { readonly node: Node; readonly identity: string }[]): number {
    return this.#decide("withdrawals_replayed", () => items.reduce((n, i) => n + this.#block(i.node, i.identity), 0), { whileHalted: true });
  }

  #block(node: Node, identity: string): number {
    checkIdentity(node, identity);
    return Number(this.#db.prepare("INSERT INTO withdrawals VALUES (?, ?) ON CONFLICT DO NOTHING").run(node, identity).changes);
  }

  withdrawn(node: Node, identity: string): boolean {
    return this.#db.prepare("SELECT 1 FROM withdrawals WHERE node = ? AND identity = ?").get(node, identity) !== undefined;
  }
  withdrawals(): { node: Node; identity: string }[] {
    return this.#db.prepare("SELECT node, identity FROM withdrawals ORDER BY node, identity").all().map((r) => ({ node: r.node as Node, identity: String(r.identity) }));
  }

  /** The first generation of a credential that was not withdrawn. Withdrawing one withdraws all before it. */
  lowestUsable(handle: string): number {
    const mine = this.withdrawals().filter((w) => w.node === "credential" && w.identity.slice(0, w.identity.lastIndexOf("#")) === handle);
    return 1 + Math.max(0, ...mine.map((w) => Number(w.identity.slice(w.identity.lastIndexOf("#") + 1))));
  }

  /** Stop every new decision. It needs no key, because stopping must work when keys are not available. */
  engageHalt(minimumEpoch = 1): number {
    return this.#decide("halted", () => {
      this.#db.prepare("UPDATE control SET halt_seq = halt_seq + (halted = 0), halted = 1, epoch = max(epoch, ?)").run(int(1, Number.MAX_SAFE_INTEGER - 1)(minimumEpoch));
      return this.status().halt_seq;
    }, { whileHalted: true });
  }

  /** Release one named halt. The epoch moves, so no profile activation, approval or cursor from before it returns. */
  releaseHalt(envelope: unknown): number {
    return this.#decide("halt_released", (draft) => {
      const { actor, body } = this.keyring.verify(envelope, "operator");
      draft.actor = actor;
      const state = this.status();
      let named: number;
      try {
        named = RELEASE(body).halt_seq;
      } catch {
        throw new Denied("halt_release_invalid");
      }
      if (!state.halted || named !== state.halt_seq) throw new Denied("halt_release_invalid");
      this.#db.exec("UPDATE control SET halted = 0, epoch = epoch + 1");
      return state.epoch + 1;
    }, { whileHalted: true });
  }

  status(): { epoch: number; halted: boolean; halt_seq: number; last_time: number } {
    const r = this.#db.prepare("SELECT epoch, halted, halt_seq, last_time FROM control").get()!;
    return { epoch: Number(r.epoch), halted: r.halted !== 0, halt_seq: Number(r.halt_seq), last_time: Number(r.last_time) };
  }

  // The path of one request: admit, dispatch, finish.

  #live(project: string, environment: Env, now: number): Profile {
    const row = this.#db.prepare("SELECT digest, body, epoch FROM profiles WHERE project = ? AND environment = ?").get(project, environment);
    if (!row || Number(row.epoch) !== this.status().epoch) throw new Denied("profile_unknown");
    if (sha256(String(row.body)) !== row.digest) throw new Denied("integrity_failed");
    if (this.withdrawn("profile", String(row.digest))) throw new Denied("profile_revoked");
    const profile = parseProfile(JSON.parse(String(row.body)));
    inTime(profile, now);
    return profile;
  }

  /** The caller's own profile. Someone who is not listed cannot tell whether the project exists. */
  #profileOf(caller: Caller, project: string, environment: Env, now: number): Profile {
    let profile: Profile;
    try {
      profile = this.#live(project, environment, now);
    } catch (error) {
      const row = this.#db.prepare("SELECT body FROM profiles WHERE project = ? AND environment = ?").get(project, environment);
      throw row && listed(JSON.parse(String(row.body)) as Profile, caller.principal) ? error : new Denied("profile_unknown");
    }
    if (!listed(profile, caller.principal)) throw new Denied("profile_unknown");
    return profile;
  }

  /** Record a refusal that was made before a profile was known. */
  refuse(actor: string | null, code: Reason): void {
    try {
      this.#decide("refused", (draft) => {
        draft.actor = actor;
        throw new Denied(code);
      }, { whileHalted: true });
    } catch (error) {
      if (!(error instanceof Denied) || error.code !== code) throw error;
    }
  }

  /** Read-only: the caller's profile and what the caller may do with it now. */
  permitted(caller: Caller, project: string, environment: Env): { profile: Profile; rules: Rule[] } {
    return this.#decide("capabilities", (draft, now) => {
      draft.actor = caller.principal.id;
      const profile = this.#profileOf(caller, project, environment, now);
      Object.assign(draft, { chain: project, environment, budget: { project, environment }, profile_digest: digest(profile), task: caller.task });
      this.#charge(profile, now, 0);
      return { profile, rules: [...RULES.values()].filter((r) => refusal(profile, caller.principal, r) === null) };
    });
  }

  #charge(profile: Profile, now: number, cost: number): void {
    const used = this.usage(profile.project, profile.environment, now);
    if (used.calls >= profile.budget.calls_per_day || used.cost + cost > profile.budget.cost_microusd_per_day) throw new Denied("budget_exhausted");
    this.#use(profile.project, profile.environment, now, 1, cost);
  }

  /** Claim the connector's idempotency key. A claim whose time is over may have changed something, so it is unknown. */
  claim(key: string, requestDigest: string, seconds: number): { state: "new" | "running" | "unknown" | "conflict" } | { state: "done"; response: Json } {
    return this.#decide("claimed", (draft, now) => {
      draft.request_digest = DIGEST(requestDigest);
      const row = this.#db.prepare("SELECT request_digest, state, until, response FROM claims WHERE key = ?").get(DIGEST(key));
      if (!row) {
        this.#db.prepare("INSERT INTO claims VALUES (?, ?, 'running', ?, NULL)").run(key, requestDigest, now + seconds);
        return { state: "new" };
      }
      if (row.request_digest !== requestDigest) return { state: "conflict" };
      if (row.state === "done") return { state: "done", response: JSON.parse(String(row.response)) as Json };
      return { state: row.state === "running" && now < Number(row.until) ? "running" : "unknown" };
    });
  }

  /** Close a claim. `null` releases it: the provider certainly did nothing. */
  settleClaim(key: string, to: { readonly state: "done"; readonly response: Json } | { readonly state: "unknown" } | null): void {
    this.#decide("claim_closed", (draft) => {
      const changed = to
        ? this.#db.prepare("UPDATE claims SET state = ?, response = ? WHERE key = ? AND state = 'running'").run(to.state, to.state === "done" ? canonical(to.response) : null, key).changes
        : this.#db.prepare("DELETE FROM claims WHERE key = ? AND state = 'running'").run(key).changes;
      if (Number(changed) !== 1) throw new Denied("attempt_unknown");
      draft.outcome = to === null ? "cancelled" : to.state === "done" ? "succeeded" : "unknown";
    }, { whileHalted: true });
  }

  /** Hold calls for one piece of work. After a crash they stay used, so a restart never gives a project more. */
  holdCalls(project: string, environment: Env, calls: number): number {
    return this.#decide("calls_held", (draft, now) => {
      Object.assign(draft, { chain: project, environment, budget: { project, environment } });
      const profile = this.#live(project, environment, now);
      if (this.usage(project, environment, now).calls + int(0, 1_000_000)(calls) > profile.budget.calls_per_day) throw new Denied("budget_exhausted");
      this.#use(project, environment, now, calls, 0);
      return now;
    });
  }

  /** Give back what was not used, to the day that paid for it. The caller makes sure that this happens once. */
  returnCalls(project: string, environment: Env, heldAt: number, calls: number): void {
    this.#decide("calls_returned", (draft) => {
      Object.assign(draft, { chain: project, environment });
      this.#db.prepare("UPDATE usage SET calls = max(0, calls - ?) WHERE project = ? AND environment = ? AND day = ?").run(int(0, 1_000_000)(calls), project, environment, day(heldAt));
    }, { whileHalted: true });
  }

  /** Add the connector's own record to a project's chain, or to the host's when no project was established. */
  note(project: { readonly name: string; readonly environment: Env; readonly keepDays: number } | null, event: Partial<AuditEvent> & Pick<AuditEvent, "event" | "outcome">, record: Json): string {
    return this.#decide(event.event, (draft, now) => {
      const chain = project?.name ?? HOST;
      const kept = this.journal.keep(chain, record, now + (project?.keepDays ?? 1) * 86_400);
      Object.assign(draft, event, { chain, environment: project?.environment ?? null, record_digest: kept });
      return kept;
    }, { whileHalted: true });
  }

  /** Decide one request completely, spend its approval and budget, and open an attempt. */
  admit(caller: Caller, request: Request, resolve: (profile: Profile, ref: string) => Target, plan: Plan | null): Admission {
    return this.#decide("admitted", (draft, now) => {
      const { project, environment } = { project: request.profile, environment: request.environment };
      const { request_id: _id, deadline_ms: _deadline, ...lasting } = request;
      const requestDigest = digest(lasting);
      Object.assign(draft, { actor: caller.principal.id, operation: request.operation, request_digest: requestDigest });
      const profile = this.#profileOf(caller, project, environment, now);
      const profileDigest = digest(profile);
      Object.assign(draft, { chain: project, environment, task: caller.task, budget: { project, environment }, profile_digest: profileDigest });
      if (this.withdrawn("principal", caller.principal.id)) throw new Denied("principal_revoked");
      const rule = RULES.get(`${request.operation}:${request.kind}`);
      if (!rule || isChange(rule) !== isChangeRequest(request)) throw new Denied("operation_unregistered");
      const target = resolve(profile, request.ref);
      draft.target = target.ref;
      const why = refusal(profile, caller.principal, rule);
      if (why) throw new Denied(why);
      if (rule.operation === "list" ? target.type !== "scope" || target.kind !== rule.scope : target.type !== "resource" || target.kind !== rule.kind)
        throw new Denied("operation_unregistered");
      let bound: Bound = {
        project, environment, principal: caller.principal, task: caller.task, profile_digest: profileDigest, epoch: this.status().epoch, admitted_at: now,
        operation: request.operation, kind: request.kind, ref: target.ref, request_digest: requestDigest, plan_digest: null, plan_expires: null,
        before_digest: null, desired_digest: null, approval_id: null, approval_digest: null, approval_expires: null, reviewer: null,
      }; // prettier-ignore
      let cost = 0;
      const attempt = randomUUID();
      if (isChangeRequest(request)) {
        const earlier = this.#db.prepare("SELECT attempt, request_digest, state, reason, bound FROM attempts WHERE project = ? AND environment = ? AND principal = ? AND idempotency_key = ?").get(project, environment, caller.principal.id, request.idempotency_key);
        if (earlier) {
          if (earlier.request_digest !== requestDigest) throw new Denied("idempotency_conflict");
          this.#charge(profile, now, 0);
          Object.assign(draft, { event: "repeated", attempt: String(earlier.attempt), plan_digest: request.plan_digest });
          return { attempt: String(earlier.attempt), profile, rule, target, bound: JSON.parse(String(earlier.bound)) as Bound, earlier: { state: String(earlier.state), reason: earlier.reason === null ? null : String(earlier.reason) } };
        }
        draft.plan_digest = request.plan_digest;
        const { approval, id, reviewer } = this.#approve(caller, request, target, profile, plan, now, draft);
        cost = plan!.max_cost_microusd;
        bound = {
          ...bound, plan_digest: request.plan_digest, plan_expires: seconds(plan!.expires_at), before_digest: plan!.base_state_digest,
          desired_digest: plan!.desired_state_digest, approval_id: approval.approval_id, approval_digest: id,
          approval_expires: seconds(approval.expires_at), reviewer,
        }; // prettier-ignore
        const open = this.#db.prepare("SELECT 1 FROM attempts WHERE resource_key = ? AND change = 1 AND state IN ('reserved','dispatched','unknown')").get(target.key);
        if (open) throw new Denied("resource_busy");
        this.#db.prepare("UPDATE approvals SET used_by = ? WHERE project = ? AND approval_id = ?").run(attempt, project, approval.approval_id);
      }
      this.#charge(profile, now, cost);
      this.#db
        .prepare("INSERT INTO attempts VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'reserved', NULL, ?, ?, ?)")
        .run(attempt, project, environment, caller.principal.id, isChange(rule) ? 1 : 0, target.key, isChangeRequest(request) ? request.idempotency_key : null, requestDigest, cost, now + Math.ceil(request.deadline_ms / 1000), canonical(bound as unknown as Json));
      Object.assign(draft, { attempt, cost_microusd: cost });
      return { attempt, profile, rule, target, bound, earlier: null };
    });
  }

  #approve(caller: Caller, request: ChangeRequest, target: Target, profile: Profile, plan: Plan | null, now: number, draft: Draft): { approval: Approval; id: string; reviewer: string } {
    if (target.type !== "resource" || target.resource.access !== "modify") throw new Denied("resource_read_only");
    if (!plan) throw new Denied("plan_unknown");
    const profileDigest = digest(profile);
    if (
      digest(plan) !== request.plan_digest || plan.project !== profile.project || plan.environment !== profile.environment ||
      plan.profile_digest !== profileDigest || plan.operation !== request.operation || plan.kind !== request.kind ||
      plan.ref !== target.ref || plan.resource_key !== target.key
    )
      throw new Denied("plan_mismatch");
    if (now < seconds(plan.created_at) || now >= seconds(plan.expires_at)) throw new Denied("plan_expired");
    if (plan.max_cost_microusd > profile.budget.cost_microusd_per_operation) throw new Denied("cost_exceeded");
    if (request.approval_id === null) throw new Denied("approval_required");
    draft.approval_id = request.approval_id;
    const row = this.#db.prepare("SELECT digest, body, reviewer, used_by FROM approvals WHERE project = ? AND approval_id = ?").get(profile.project, request.approval_id);
    if (!row) throw new Denied("approval_required");
    const id = String(row.digest);
    const reviewer = (draft.reviewer = String(row.reviewer));
    if (sha256(String(row.body)) !== id) throw new Denied("integrity_failed");
    const a = parseApproval(JSON.parse(String(row.body)) as Json);
    if (row.used_by !== null) throw new Denied("approval_consumed");
    if (this.withdrawn("approval", id)) throw new Denied("approval_revoked");
    if (a.policy_epoch !== this.status().epoch) throw new Denied("epoch_stale");
    if (now < seconds(a.issued_at) || now >= seconds(a.expires_at)) throw new Denied("approval_expired");
    if (!profile.reviewers.includes(reviewer) || reviewer === caller.principal.id || this.withdrawn("principal", reviewer)) throw new Denied("reviewer_denied");
    if (
      a.principal.id !== caller.principal.id || a.principal.kind !== caller.principal.kind || a.task !== caller.task ||
      a.project !== profile.project || a.environment !== profile.environment || a.profile_digest !== profileDigest ||
      a.operation !== plan.operation || a.resource_key !== target.key || a.expected_state_digest !== plan.base_state_digest ||
      a.plan_digest !== request.plan_digest || a.artifact_digest !== plan.artifact_digest
    )
      throw new Denied("approval_mismatch");
    if (plan.max_cost_microusd > a.max_cost_microusd) throw new Denied("cost_exceeded");
    return { approval: a, id, reviewer };
  }

  /** Everything that can change while an attempt is prepared or running. */
  #recheck(bound: Bound, now: number): void {
    const profile = this.#live(bound.project, bound.environment, now);
    if (bound.epoch !== this.status().epoch) throw new Denied("epoch_stale");
    if (digest(profile) !== bound.profile_digest) throw new Denied("profile_conflict");
    if (this.withdrawn("principal", bound.principal.id)) throw new Denied("principal_revoked");
    if (bound.plan_expires !== null && now >= bound.plan_expires) throw new Denied("plan_expired");
    if (bound.approval_expires !== null && now >= bound.approval_expires) throw new Denied("approval_expired");
    if (bound.approval_digest !== null && this.withdrawn("approval", bound.approval_digest)) throw new Denied("approval_revoked");
    if (bound.reviewer !== null && this.withdrawn("principal", bound.reviewer)) throw new Denied("reviewer_denied");
  }

  #attempt(attempt: string): { state: string; bound: Bound; reserved: number; lease: number; change: boolean } {
    const row = this.#db.prepare("SELECT state, bound, reserved, lease_until, change FROM attempts WHERE attempt = ?").get(attempt);
    if (!row) throw new Denied("attempt_unknown");
    return { state: String(row.state), bound: JSON.parse(String(row.bound)) as Bound, reserved: Number(row.reserved), lease: Number(row.lease_until), change: row.change === 1 };
  }

  #describe(draft: Draft, attempt: string, b: Bound): void {
    Object.assign(draft, {
      chain: b.project, environment: b.environment, actor: b.principal.id, task: b.task, operation: b.operation, target: b.ref, attempt,
      profile_digest: b.profile_digest, plan_digest: b.plan_digest, approval_id: b.approval_id, reviewer: b.reviewer, request_digest: b.request_digest,
    }); // prettier-ignore
  }

  /** The last check. It is recorded before the provider is called, so an effect without a record cannot happen. */
  dispatch(attempt: string, generation: number, handle: string, observed: string | null): void {
    this.#decide("dispatched", (draft, now) => {
      const { state, bound } = this.#attempt(attempt);
      this.#describe(draft, attempt, bound);
      draft.credential_generation = generation;
      if (state !== "reserved") throw new Denied("attempt_unknown");
      this.#recheck(bound, now);
      if (generation < this.lowestUsable(handle)) throw new Denied("credential_revoked");
      if (bound.before_digest !== null && observed !== bound.before_digest) throw new Denied("state_changed");
      this.#db.prepare("UPDATE attempts SET state = 'dispatched' WHERE attempt = ?").run(attempt);
    });
  }

  /** For the provider adapter between steps, and for the last look before data leaves. Null means: go on.
   * Without a credential it answers for work that has not contacted the provider. */
  stillAuthorized(attempt: string, handle: string | null, generation = 0): Reason | null {
    try {
      const control = this.status();
      if (control.halted) return "halted";
      const { state, bound } = this.#attempt(attempt);
      if (state !== (handle === null ? "reserved" : "dispatched")) return "attempt_unknown";
      this.#recheck(bound, Math.max(this.#clock(), control.last_time));
      return handle !== null && generation < this.lowestUsable(handle) ? "credential_revoked" : null;
    } catch (error) {
      return codeOf(error);
    }
  }

  /** Record the one terminal state of an attempt, or that its effect is unknown. Works during a halt. */
  finish(attempt: string, to: Final, result: { reason?: Reason; status?: number | null; cost?: number; evidence?: Json; keepDays?: number } = {}): { event: string; evidence: string | null } {
    return this.#decide("finished", (draft, now) => {
      const { state, bound, reserved } = this.#attempt(attempt);
      this.#describe(draft, attempt, bound);
      if (!(state === "dispatched" || (state === "reserved" && to === "cancelled"))) throw new Denied("attempt_unknown");
      this.#db.prepare("UPDATE attempts SET state = ?, reason = ? WHERE attempt = ?").run(to, result.reason ?? null, attempt);
      // An unknown effect may have cost everything that was reserved.
      const cost = to === "unknown" ? reserved : to === "cancelled" ? 0 : (result.cost ?? 0);
      // The difference belongs to the day that paid the reservation.
      if (cost !== reserved) this.#use(bound.project, bound.environment, bound.admitted_at, 0, cost - reserved);
      const evidence = result.evidence === undefined ? null : this.journal.keep(bound.project, result.evidence, now + (result.keepDays ?? 1) * 86_400);
      Object.assign(draft, { outcome: to, reason: result.reason ?? null, provider_status: result.status ?? null, cost_microusd: cost, response_digest: evidence });
      return { evidence };
    }, { whileHalted: true }) as { event: string; evidence: string | null };
  }

  /** After a crash: what never reached the provider is cancelled, and what may have reached it becomes unknown.
   * `all` also ends attempts whose deadline is not over. Only a restore may ask for it: nobody works on its copy. */
  recover(all = false): { cancelled: number; unknown: number; failed: number } {
    const out = { cancelled: 0, unknown: 0, failed: 0 };
    const now = Math.max(this.#clock(), this.status().last_time);
    for (const row of this.#db.prepare("SELECT attempt, state, change FROM attempts WHERE state IN ('reserved','dispatched') AND lease_until < ?").all(all ? Number.MAX_SAFE_INTEGER : now)) {
      try {
        if (row.state === "reserved") {
          this.finish(String(row.attempt), "cancelled", { reason: "internal" });
          out.cancelled++;
        } else {
          // A read has no effect to be unsure about.
          const to = row.change === 1 ? "unknown" : "failed";
          this.finish(String(row.attempt), to, { reason: "internal" });
          out[to]++;
        }
      } catch (error) {
        if (codeOf(error) !== "attempt_unknown") throw error; // Its own process finished it in the meantime.
      }
    }
    return out;
  }

  unresolved(project?: string): { attempt: string; bound: Bound }[] {
    const rows = this.#db.prepare("SELECT attempt, bound FROM attempts WHERE state = 'unknown' ORDER BY rowid").all();
    return rows.map((r) => ({ attempt: String(r.attempt), bound: JSON.parse(String(r.bound)) as Bound })).filter((r) => project === undefined || r.bound.project === project);
  }

  /** Whether an unknown effect may be looked up now, and with which profile. */
  reconcilable(attempt: string): { bound: Bound; profile: Profile } {
    return this.#decide("reconciliation_started", (draft, now) => {
      const { state, bound, lease } = this.#attempt(attempt);
      this.#describe(draft, attempt, bound);
      if (state !== "unknown") throw new Denied("attempt_unknown");
      if (now < lease + SETTLE_SECONDS) throw new Denied("settle_time_not_reached");
      return { bound, profile: this.#live(bound.project, bound.environment, now) };
    });
  }

  /** Close an unknown effect from the state that was read back. Neither state seen: a person must look. */
  reconcile(attempt: string, observed: string): "applied" | "not_applied" | "unresolved" {
    return this.#decide("reconciled", (draft) => {
      const { state, bound } = this.#attempt(attempt);
      this.#describe(draft, attempt, bound);
      draft.response_digest = DIGEST(observed);
      if (state !== "unknown") throw new Denied("attempt_unknown");
      const result = observed === bound.desired_digest ? "applied" : observed === bound.before_digest ? "not_applied" : "unresolved";
      draft.outcome = result === "applied" ? "succeeded" : result === "not_applied" ? "failed" : "unknown";
      if (result !== "unresolved") this.#db.prepare("UPDATE attempts SET state = ?, reason = 'reconciled' WHERE attempt = ?").run(draft.outcome, attempt);
      return result;
    });
  }

  /** An operator's signed finding, for an effect that reading back could not settle. */
  resolve(envelope: unknown): void {
    this.#decide("resolved_by_operator", (draft) => {
      const { actor, body } = this.keyring.verify(envelope, "operator");
      const finding = RESOLUTION(body);
      const { state, bound } = this.#attempt(finding.attempt);
      this.#describe(draft, finding.attempt, bound);
      draft.actor = actor;
      if (state !== "unknown") throw new Denied("attempt_unknown");
      draft.outcome = finding.finding === "applied" ? "succeeded" : "failed";
      this.#db.prepare("UPDATE attempts SET state = ?, reason = 'operator' WHERE attempt = ?").run(draft.outcome, finding.attempt);
    });
  }

  stateOf(attempt: string): string {
    return this.#attempt(attempt).state;
  }

  /** Attempts per state, to compare with the audit chain. */
  attempts(): { attempt: string; project: string; state: string }[] {
    return this.#db.prepare("SELECT attempt, project, state FROM attempts ORDER BY rowid").all().map((r) => ({ attempt: String(r.attempt), project: String(r.project), state: String(r.state) }));
  }

  profileStates(): { project: string; environment: Env; digest: string; active: boolean }[] {
    const epoch = this.status().epoch;
    return this.#db.prepare("SELECT project, environment, digest, epoch FROM profiles ORDER BY project, environment").all().map((r) => ({
      project: String(r.project), environment: r.environment as Env, digest: String(r.digest), active: Number(r.epoch) === epoch && !this.withdrawn("profile", String(r.digest)),
    })); // prettier-ignore
  }

  purgeEvidence(): number {
    return this.#decide("evidence_purged", (_draft, now) => this.journal.purge(now), { whileHalted: true });
  }

  /** A consistent copy of the whole file. */
  copyTo(target: string): void {
    this.#db.prepare("VACUUM INTO ?").run(target);
  }
}

const IDENTITY: Readonly<Record<Node, RegExp>> = {
  profile: /^[0-9a-f]{64}$/,
  approval: /^[0-9a-f]{64}$/,
  principal: /^[a-z][a-z0-9-]{0,62}$/,
  credential: /^vault:\/\/[a-z0-9-]+\/(?:dev|staging|prod)\/[a-z0-9-]+#[1-9]\d{0,8}$/,
};
/** A misspelt withdrawal must fail loudly, or someone would believe that something was withdrawn. */
function checkIdentity(node: Node, identity: string): void {
  if (!Object.hasOwn(IDENTITY, node) || !IDENTITY[node].test(identity)) throw new Denied("identifier_malformed");
}
const day = (now: number): number => Math.floor(now / 86_400);
const listed = (p: Profile, who: Principal): boolean => p.principals.some((x) => x.id === who.id && x.kind === who.kind);

function inTime(p: Profile, now: number): void {
  if (now < seconds(p.not_before) || now >= seconds(p.expires_at)) throw new Denied("profile_expired");
}

/** The intersection of profile, caller and phase for one rule. Null means allowed. */
function refusal(p: Profile, who: Principal, rule: Rule): Reason | null {
  const mine = p.principals.find((x) => x.id === who.id && x.kind === who.kind);
  if (!mine) return "principal_denied";
  if (!mine.operations.includes(rule.operation)) return "operation_denied";
  if (!p.operations.some((o) => o.operation === rule.operation && o.kinds.includes(rule.kind))) return "operation_denied";
  if (p.phase < phaseIn(rule, p.environment)) return "operation_denied";
  if (rule.risk === "S" && !mine.sensitive) return "sensitive_view_denied";
  return null;
}

function objects(db: DatabaseSync): string {
  return canonical(db.prepare("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name").all().map((r) => [String(r.name), String(r.sql)]));
}
let expected: string | undefined;
function expectedObjects(): string {
  if (expected === undefined) {
    const db = new DatabaseSync(":memory:");
    db.exec(SCHEMA);
    expected = objects(db);
    db.close();
  }
  return expected;
}
