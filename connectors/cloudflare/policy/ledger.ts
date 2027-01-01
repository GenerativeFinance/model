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
import { type Approval, type ChangeRequest, hasSteps, isChangeRequest, parseApproval, type Plan, type Request, type StepPlan } from "./documents.ts";
import type { Keyring } from "./keyring.ts";
import { isChange, isScopeRead, phaseIn, type Rule, RULES } from "./operations.ts";
import { codeOf, Denied, type Reason } from "./reasons.ts";
import { closed, DIGEST, ENV, type Env, int, NAME, oneOf, seconds, text } from "./shape.ts";
import { checkSteps, jobRef, stateAfter, UPLOAD } from "./state.ts";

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
CREATE TABLE releases (release TEXT PRIMARY KEY, project TEXT NOT NULL, environment TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('open','done','stopped','held','recovered','closed')), reason TEXT, cost INTEGER NOT NULL, opened_at INTEGER NOT NULL, repairs TEXT) STRICT;
CREATE UNIQUE INDEX one_release ON releases (project, environment) WHERE state IN ('open','held');
CREATE TRIGGER releases_forward BEFORE UPDATE ON releases WHEN NOT (OLD.state = 'open' AND NEW.state IN ('done','stopped','held') OR OLD.state = 'held' AND NEW.state IN ('recovered','closed')) OR NEW.digest != OLD.digest OR NEW.cost != OLD.cost OR NEW.repairs IS NOT OLD.repairs BEGIN SELECT RAISE(ABORT, 'final'); END;
CREATE TRIGGER releases_kept BEFORE DELETE ON releases BEGIN SELECT RAISE(ABORT, 'final'); END;
CREATE TABLE sequences (plan_digest TEXT PRIMARY KEY, release TEXT NOT NULL REFERENCES releases, position INTEGER NOT NULL, resource_key TEXT NOT NULL, depends_on TEXT NOT NULL, bound TEXT NOT NULL, UNIQUE (release, position)) STRICT;
CREATE TRIGGER sequences_fixed BEFORE UPDATE ON sequences BEGIN SELECT RAISE(ABORT, 'final'); END;
CREATE TRIGGER sequences_kept BEFORE DELETE ON sequences BEGIN SELECT RAISE(ABORT, 'final'); END;
CREATE TABLE steps (plan_digest TEXT NOT NULL REFERENCES sequences, step INTEGER NOT NULL, grant_body TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('pending','sent','unknown','done','failed')), attempt TEXT, version TEXT, newest TEXT, beside TEXT, PRIMARY KEY (plan_digest, step)) STRICT;
CREATE TRIGGER steps_forward BEFORE UPDATE ON steps WHEN NEW.grant_body != OLD.grant_body OR NOT (OLD.state = 'pending' AND NEW.state = 'sent' OR OLD.state = 'sent' AND NEW.state IN ('unknown','done','failed') OR OLD.state = 'unknown' AND NEW.state IN ('done','failed')) BEGIN SELECT RAISE(ABORT, 'no way back'); END;
CREATE TRIGGER steps_kept BEFORE DELETE ON steps BEGIN SELECT RAISE(ABORT, 'no way back'); END;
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
const CLOSURE = closed({ contract: oneOf("gefi.cloudflare.release-closure.v1"), project: NAME, environment: ENV, release_digest: DIGEST });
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
  /** The attempt carries out steps of this plan, one after another. */
  readonly stepwise: boolean;
}
/** What exactly one step may do. It is stored when the release is reserved, and compared when the step is sent. */
export interface Grant {
  readonly principal: Principal;
  readonly project: string;
  readonly environment: Env;
  readonly resource_key: string;
  readonly operation: string;
  readonly before_digest: string;
  readonly after_digest: string;
  readonly body_digest: string | null;
  readonly artifact_digest: string | null;
  readonly epoch: number;
  readonly expires: number;
  readonly max_cost_microusd: number;
}
export type StepState = "pending" | "sent" | "unknown" | "done" | "failed";
/** One request on its way out, as the policy read it from its bytes. */
export interface SentStep {
  readonly operation: string;
  readonly observed: string;
  /** Digests of the body. Two spellings can lead to the same bytes. */
  readonly bodies: readonly string[];
  /** The state that the body leads to, or null for an operation of which that cannot be said. */
  readonly result: string | null;
  /** Which deployment was the newest just before. */
  readonly newest: string | null;
  /** Digest of the settings that the change does not cover, just before. */
  readonly beside: string | null;
}
export interface StepRow {
  readonly step: number;
  readonly grant: Grant;
  readonly state: StepState;
  readonly attempt: string | null;
  /** The handle of the version that this step uploaded. */
  readonly version: string | null;
  /** Digest of what the change must leave alone, as it was just before it was sent. */
  readonly beside: string | null;
}
export type ReleaseState = "open" | "done" | "stopped" | "held" | "recovered" | "closed";
export interface ReleaseStatus {
  readonly release_digest: string;
  readonly state: ReleaseState;
  readonly reason: Reason | null;
  readonly parts: readonly { readonly plan_digest: string; readonly resource_key: string; readonly approval_id: string; readonly reviewer: string; readonly approval_digest: string; readonly expires: number; readonly principal: Principal; readonly steps: readonly StepRow[] }[];
}
/** One plan of a release with the approval that was given for it. */
export interface Part {
  readonly request: ChangeRequest;
  readonly plan: StepPlan;
}
interface Member {
  readonly plan_digest: string;
  readonly resource_key: string;
  readonly position: number;
  readonly depends_on: readonly number[];
  readonly bound: Bound;
  readonly steps: readonly StepRow[];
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

export type Row = Readonly<Record<string, string | number | null>>;

export class Ledger {
  readonly path: string;
  readonly journal: Journal;
  readonly #db: DatabaseSync;
  readonly keyring: Keyring;
  readonly #clock: () => number;
  #seen = 0; // The latest time of this process, for when the file could not take it.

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
      if (formatOf(this.#db) !== "current") throw new Denied("integrity_failed");
      for (const chain of this.journal.chains()) this.journal.verify(chain);
      this.#adoptTime();
    } catch (error) {
      this.#db.close();
      throw error instanceof Denied ? error : new Denied("integrity_failed");
    }
  }

  close(): void {
    this.#db.close();
  }

  /**
   * An earlier version forgot the time of a refusal, but its event still shows it. A time before the newest event that
   * was not refused is no such case. No version leaves that behind, so it stays as it is and `disagreements` names it.
   * Refusals above the cap have no event. Of those only the day is known.
   */
  #adoptTime(): void {
    const latest = (which: string): number => Number(this.#db.prepare(`SELECT max(json_extract(body, '$.at')) AS at FROM audit WHERE ${which}`).get()?.at ?? 0);
    const [last, allowed] = [this.status().last_time, latest("json_extract(body, '$.outcome') != 'denied'")];
    const silent = Number(this.#db.prepare("SELECT max(day) AS day FROM usage WHERE unbudgeted > ?").get(MAX_UNBUDGETED_EVENTS)?.day ?? 0);
    const seen = Math.max(latest("true"), silent * DAY);
    if (last >= allowed && last < seen) this.#db.prepare("UPDATE control SET last_time = ? WHERE last_time < ?").run(seen, seen);
  }

  /** Null when the clock itself says that it cannot be trusted. A halt and a withdrawal work without it. */
  #read(): number | null {
    try {
      const now = this.#clock();
      this.#seen = Math.max(this.#seen, now);
      return now;
    } catch {
      return null;
    }
  }

  /** One audited decision. A refusal undoes every change and leaves only its event and its cost of one call. */
  #decide<T>(event: string, work: (draft: Draft, now: number) => T, options: { whileHalted?: boolean } = {}): T {
    const draft: Draft = { ...BLANK, event, outcome: "allowed", chain: HOST, budget: null };
    this.#db.exec("BEGIN IMMEDIATE");
    try {
      const control = this.status();
      const floor = Math.max(control.last_time, this.#seen);
      const clock = this.#read();
      const now = Math.max(clock ?? 0, floor);
      // Before the savepoint: a refusal undoes its work, and not that it was this late. An approval that was refused as
      // expired would otherwise work again after the clock went back.
      this.#db.prepare("UPDATE control SET last_time = ?").run(now);
      this.#db.exec("SAVEPOINT work");
      try {
        if ((clock === null || clock < floor) && !options.whileHalted) throw new Denied("clock_moved_backwards");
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
      draft.request_digest = id;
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
      draft.request_digest = digest([node, identity]);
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
  permitted(caller: Caller, project: string, environment: Env): { profile: Profile; rules: Rule[]; epoch: number; at: number } {
    return this.#decide("capabilities", (draft, now) => {
      draft.actor = caller.principal.id;
      const profile = this.#profileOf(caller, project, environment, now);
      Object.assign(draft, { chain: project, environment, budget: { project, environment }, profile_digest: digest(profile), task: caller.task });
      this.#charge(profile, now, 0);
      return { profile, rules: [...RULES.values()].filter((r) => refusal(profile, caller.principal, r) === null), epoch: this.status().epoch, at: now };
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
        draft.response_digest = key;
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
      Object.assign(draft, { request_digest: key, response_digest: to?.state === "done" ? digest(to.response) : null });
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
      const whole = isScopeRead(rule) ? rule.kind : rule.operation === "list" ? rule.scope : null;
      if (whole !== null ? target.type !== "scope" || target.kind !== whole : target.type !== "resource" || target.kind !== rule.kind)
        throw new Denied("operation_unregistered");
      // A zone may be shared. Its events are only for a project that owns the zone itself.
      if (isScopeRead(rule) && target.type === "scope" && target.kind === "zone" && !profile.resources.some((r) => r.kind === "zone" && r.zone === target.alias)) throw new Denied("resource_unknown");
      let bound: Bound = {
        project, environment, principal: caller.principal, task: caller.task, profile_digest: profileDigest, epoch: this.status().epoch, admitted_at: now,
        operation: request.operation, kind: request.kind, ref: target.ref, request_digest: requestDigest, plan_digest: null, plan_expires: null,
        before_digest: null, desired_digest: null, approval_id: null, approval_digest: null, approval_expires: null, reviewer: null, stepwise: false,
      }; // prettier-ignore
      let cost = 0;
      let opened = false;
      const attempt = randomUUID();
      if (isChangeRequest(request)) {
        const earlier = this.#db.prepare("SELECT attempt, request_digest, state, reason, bound FROM attempts WHERE project = ? AND environment = ? AND principal = ? AND idempotency_key = ?").get(project, environment, caller.principal.id, request.idempotency_key);
        if (earlier) {
          if (earlier.request_digest !== requestDigest || (JSON.parse(String(earlier.bound)) as Bound).task !== caller.task) throw new Denied("idempotency_conflict");
          this.#charge(profile, now, 0);
          Object.assign(draft, { event: "repeated", attempt: String(earlier.attempt), plan_digest: request.plan_digest });
          return { attempt: String(earlier.attempt), profile, rule, target, bound: JSON.parse(String(earlier.bound)) as Bound, earlier: { state: String(earlier.state), reason: earlier.reason === null ? null : String(earlier.reason) } };
        }
        draft.plan_digest = request.plan_digest;
        const known = plan !== null && hasSteps(plan) ? this.#member(request.plan_digest) : null;
        opened = plan !== null && hasSteps(plan) && !known;
        bound = this.#approve(bound, caller, request, target, profile, plan, now, draft, known !== null);
        const busy = this.#db.prepare("SELECT 1 FROM attempts WHERE resource_key = ? AND change = 1 AND state IN ('reserved','dispatched','unknown')").get(target.key);
        if (busy) throw new Denied("resource_busy");
        if (plan !== null && hasSteps(plan)) {
          if (!known) {
            if (plan.release.resource_keys.length !== 1) throw new Denied("release_not_reserved");
            this.#open(profile, [{ plan, bound, target }], now);
          } else if (known.bound.approval_id !== bound.approval_id) throw new Denied("approval_mismatch");
          this.#next(request.plan_digest, now);
        } else {
          this.#release(project, environment, now, null);
          cost = plan!.max_cost_microusd;
          this.#db.prepare("UPDATE approvals SET used_by = ? WHERE project = ? AND approval_id = ?").run(attempt, project, bound.approval_id);
        }
      }
      this.#charge(profile, now, cost);
      this.#db
        .prepare("INSERT INTO attempts VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'reserved', NULL, ?, ?, ?)")
        .run(attempt, project, environment, caller.principal.id, isChange(rule) ? 1 : 0, target.key, isChangeRequest(request) ? request.idempotency_key : null, requestDigest, cost, now + Math.ceil(request.deadline_ms / 1000), canonical(bound as unknown as Json));
      Object.assign(draft, { attempt, cost_microusd: cost, response_digest: digest([this.#madeFor(attempt), opened ? this.#madeOf(this.#releaseOf(bound.plan_digest!).release) : null]) });
      return { attempt, profile, rule, target, bound, earlier: null };
    });
  }

  /** Whether the plan and its approval allow this change by this caller now. `resumed` when the approval already carries this plan. */
  #approve(bound: Bound, caller: Caller, request: ChangeRequest, target: Target, profile: Profile, plan: Plan | null, now: number, draft: Draft, resumed: boolean): Bound {
    if (target.type !== "resource" || target.resource.access !== "modify") throw new Denied("resource_read_only");
    if (!plan) throw new Denied("plan_unknown");
    if (!hasSteps(plan) && profile.environment !== "dev") throw new Denied("steps_invalid");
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
    const a: Approval = parseApproval(JSON.parse(String(row.body)) as Json);
    if (row.used_by !== null && !(resumed && row.used_by === request.plan_digest)) throw new Denied("approval_consumed");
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
    return {
      ...bound, plan_digest: request.plan_digest, plan_expires: seconds(plan.expires_at), before_digest: plan.base_state_digest, desired_digest: plan.desired_state_digest,
      approval_id: a.approval_id, approval_digest: id, approval_expires: seconds(a.expires_at), reviewer, stepwise: hasSteps(plan),
    }; // prettier-ignore
  }

  // Releases. A release is reserved as a whole. Its steps then run one by one, in one call or in several.

  #steps(planDigest: string): StepRow[] {
    return this.#db.prepare("SELECT step, grant_body, state, attempt, version, beside FROM steps WHERE plan_digest = ? ORDER BY step").all(planDigest).map((r) => ({
      step: Number(r.step), grant: JSON.parse(String(r.grant_body)) as Grant, state: r.state as StepState, attempt: r.attempt === null ? null : String(r.attempt), version: r.version === null ? null : String(r.version), beside: r.beside === null ? null : String(r.beside),
    })); // prettier-ignore
  }
  #members(where: "release" | "plan_digest", value: string): Member[] {
    return this.#db.prepare(`SELECT plan_digest, resource_key, position, depends_on, bound FROM sequences WHERE ${where} = ? ORDER BY position`).all(value).map((r) => ({
      plan_digest: String(r.plan_digest), resource_key: String(r.resource_key), position: Number(r.position), depends_on: JSON.parse(String(r.depends_on)) as number[],
      bound: JSON.parse(String(r.bound)) as Bound, steps: this.#steps(String(r.plan_digest)),
    })); // prettier-ignore
  }
  #member(planDigest: string): Member | null {
    return this.#members("plan_digest", planDigest)[0] ?? null;
  }
  #releaseOf(planDigest: string): { release: string; state: ReleaseState; reason: Reason | null; digest: string } {
    const r = this.#db.prepare("SELECT r.release, r.state, r.reason, r.digest FROM releases r JOIN sequences s ON s.release = r.release WHERE s.plan_digest = ?").get(planDigest);
    if (!r) throw new Denied("attempt_unknown");
    return { release: String(r.release), state: r.state as ReleaseState, reason: r.reason as Reason | null, digest: String(r.digest) };
  }

  /** Why the authority of a release is over, or null. One lost approval ends it for every part. */
  #ended(members: readonly Member[], now: number): Reason | null {
    try {
      for (const m of members) {
        // What is complete needs no more time, but its approval must not have been withdrawn.
        const complete = m.steps.every((s) => s.state === "done");
        this.#recheck(complete ? { ...m.bound, plan_expires: null, approval_expires: null } : m.bound, now);
      }
      return null;
    } catch (error) {
      return codeOf(error);
    }
  }

  /** End a release, and give back what its unsent steps would have cost. It keeps the environment if it, or what it was to repair, changed anything. */
  #end(release: string, state: "done" | "stop", reason: Reason | null): void {
    const row = this.#db.prepare("SELECT project, environment, cost, opened_at, repairs FROM releases WHERE release = ? AND state = 'open'").get(release);
    if (!row) return;
    const steps = this.#members("release", release).flatMap((m) => m.steps);
    const sent = steps.filter((s) => s.state !== "pending");
    const changed = sent.some((s) => s.state !== "failed" && s.grant.before_digest !== s.grant.after_digest);
    this.#db.prepare("UPDATE releases SET state = ?, reason = ? WHERE release = ?").run(state === "done" ? "done" : changed || row.repairs !== null ? "held" : "stopped", reason, release);
    this.#use(String(row.project), row.environment as Env, Number(row.opened_at), 0, sent.reduce((sum, s) => sum + s.grant.max_cost_microusd, 0) - Number(row.cost));
  }

  /**
   * Make room for a new change in this environment, or refuse it. `repairs` names a stopped release and what is repaired.
   * Returns the stopped release whose hold on the environment goes over to the new one.
   */
  #release(project: string, environment: Env, now: number, repairs: { digest: string; keys: readonly string[] } | null): string | null {
    const find = () => this.#db.prepare("SELECT release, digest, state, repairs FROM releases WHERE project = ? AND environment = ? AND state IN ('open','held')").get(project, environment);
    let row = find();
    if (row?.state === "open") {
      const why = this.#ended(this.#members("release", String(row.release)), now);
      if (why) this.#end(String(row.release), "stop", why);
      row = find();
    }
    if (!row) {
      if (!repairs) return null;
      // A finished release may turn out to be bad, for example when a health check fails afterwards. Only the newest
      // one can be named, and only by a change of one of its resources. This allows nothing beyond the new approval.
      const last = this.#db.prepare("SELECT release, digest, state FROM releases WHERE project = ? AND environment = ? ORDER BY rowid DESC LIMIT 1").get(project, environment);
      const touched = last?.state === "done" && last.digest === repairs.digest && this.#members("release", String(last.release)).some((m) => repairs.keys.includes(m.resource_key));
      if (!touched) throw new Denied("recovery_incomplete");
      return null;
    }
    if (row.state !== "held" || !repairs) throw new Denied("environment_busy");
    const unfinished = this.#members("release", String(row.release)).filter((m) => {
      const moved = m.steps.some((s) => ["sent", "unknown", "done"].includes(s.state) && s.grant.before_digest !== s.grant.after_digest);
      // A repair that did not finish still owes everything that it took over.
      return (moved || row.repairs !== null) && !m.steps.every((s) => s.state === "done");
    });
    if (row.digest !== repairs.digest || !unfinished.every((m) => repairs.keys.includes(m.resource_key))) throw new Denied("recovery_incomplete");
    this.#db.prepare("UPDATE releases SET state = 'recovered' WHERE release = ?").run(String(row.release));
    return String(row.release);
  }

  /** Reserve a whole release: its environment, its resources, its approvals and its cost. All of it or nothing. */
  #open(profile: Profile, parts: readonly { plan: StepPlan; bound: Bound; target: Target }[], now: number): void {
    const { project, environment } = profile;
    for (const { plan, target } of parts) checkSteps(plan, target.type === "resource" ? target.resource.id : "");
    const first = parts[0]!.plan;
    const keys = first.release.resource_keys;
    const whole =
      parts.length === keys.length &&
      parts.every(({ plan }, i) => plan.release.position === i && plan.release.digest === first.release.digest && canonical(plan.release.resource_keys) === canonical(keys) && plan.recovers === first.recovers);
    const id = digest([project, environment, first.release.digest]);
    if (!whole || this.#db.prepare("SELECT 1 FROM releases WHERE release = ?").get(id)) throw new Denied("release_mismatch");
    if (this.#db.prepare("SELECT 1 FROM attempts WHERE project = ? AND environment = ? AND change = 1 AND state IN ('reserved','dispatched','unknown')").get(project, environment)) throw new Denied("environment_busy");
    const repaired = this.#release(project, environment, now, first.recovers === null ? null : { digest: first.recovers, keys });
    const cost = parts.reduce((sum, { plan }) => sum + plan.max_cost_microusd, 0);
    this.#charge(profile, now, cost);
    this.#db.prepare("INSERT INTO releases VALUES (?, ?, ?, ?, 'open', NULL, ?, ?, ?)").run(id, project, environment, first.release.digest, cost, now, repaired);
    for (const { plan, bound } of parts) {
      const plan_digest = bound.plan_digest!;
      this.#db.prepare("UPDATE approvals SET used_by = ? WHERE project = ? AND approval_id = ?").run(plan_digest, project, bound.approval_id);
      this.#db.prepare("INSERT INTO sequences VALUES (?, ?, ?, ?, ?, ?)").run(plan_digest, id, plan.release.position, plan.resource_key, canonical(plan.release.depends_on), canonical(bound as unknown as Json));
      plan.steps.forEach((step, n) => {
        const grant: Grant = {
          principal: bound.principal, project, environment, resource_key: plan.resource_key, operation: step.operation, before_digest: step.state_digest, after_digest: stateAfter(plan, n),
          body_digest: step.body_digest, artifact_digest: plan.artifact_digest, epoch: bound.epoch, expires: Math.min(bound.plan_expires!, bound.approval_expires!), max_cost_microusd: step.max_cost_microusd,
        }; // prettier-ignore
        this.#db.prepare("INSERT INTO steps VALUES (?, ?, ?, 'pending', NULL, NULL, NULL, NULL)").run(plan_digest, n, canonical(grant as unknown as Json));
      });
    }
  }

  /** The step that comes next, if the release may go on. */
  #next(planDigest: string, now: number): StepRow {
    const { release, state } = this.#releaseOf(planDigest);
    if (state === "done") throw new Denied("approval_consumed");
    if (state !== "open") throw new Denied("release_stopped");
    const members = this.#members("release", release);
    const why = this.#ended(members, now);
    if (why) throw new Denied(why);
    // Also a step that is on its way: its process may have died, and then nobody knows how it ended.
    if (members.some((m) => m.steps.some((s) => s.state !== "done" && s.state !== "pending"))) throw new Denied("resource_busy");
    const mine = members.find((m) => m.plan_digest === planDigest)!;
    if (!mine.depends_on.every((d) => members[d]!.steps.every((s) => s.state === "done"))) throw new Denied("dependency_incomplete");
    const next = mine.steps.find((s) => s.state !== "done");
    if (!next) throw new Denied("approval_consumed");
    return next;
  }

  /**
   * Reserve a release of one or more resources before its first step. `stateOf` is what the policy itself has just seen
   * of a resource. Every plan, approval, target and state is checked, in one transaction with the reservation.
   */
  reserveRelease(caller: Caller, project: string, environment: Env, parts: readonly Part[], resolve: (profile: Profile, ref: string) => Target, stateOf: (key: string) => string | null): string {
    return this.#decide("release_reserved", (draft, now) => {
      Object.assign(draft, { actor: caller.principal.id, task: caller.task });
      const profile = this.#profileOf(caller, project, environment, now);
      const profileDigest = digest(profile);
      Object.assign(draft, { chain: project, environment, budget: { project, environment }, profile_digest: profileDigest });
      if (parts.length === 0) throw new Denied("release_mismatch");
      const checked = parts.map(({ request, plan }) => {
        const rule = RULES.get(`${plan.operation}:${plan.kind}`);
        if (!rule || !isChange(rule) || request.profile !== project || request.environment !== environment) throw new Denied("operation_unregistered");
        const target = resolve(profile, plan.ref);
        const why = refusal(profile, caller.principal, rule);
        if (why) throw new Denied(why);
        const bound = this.#approve({
          project, environment, principal: caller.principal, task: caller.task, profile_digest: profileDigest, epoch: this.status().epoch, admitted_at: now, operation: plan.operation, kind: plan.kind,
          ref: target.ref, request_digest: digest(request), plan_digest: null, plan_expires: null, before_digest: null, desired_digest: null, approval_id: null, approval_digest: null,
          approval_expires: null, reviewer: null, stepwise: true,
        }, caller, request, target, profile, plan, now, draft, false); // prettier-ignore
        if (this.withdrawn("principal", caller.principal.id)) throw new Denied("principal_revoked");
        const seen = stateOf(target.key);
        if (seen === null) throw new Denied("observation_missing");
        if (seen !== plan.base_state_digest) throw new Denied("state_changed");
        return { plan, bound, target };
      });
      this.#open(profile, checked, now);
      const { digest: release } = parts[0]!.plan.release;
      Object.assign(draft, { request_digest: release, response_digest: digest([null, this.#madeOf(digest([project, environment, release]))]), approval_id: null, reviewer: null, cost_microusd: checked.reduce((sum, c) => sum + c.plan.max_cost_microusd, 0) });
      return release;
    });
  }

  /** The next step of an attempt, before it is sent. A refusal here means that nothing was sent. */
  sendStep(attempt: string, generation: number, handle: string, asked: SentStep): StepRow {
    return this.#decide("step_sent", (draft, now) => {
      const { state, bound } = this.#attempt(attempt);
      this.#describe(draft, attempt, bound);
      draft.operation = asked.operation;
      draft.credential_generation = generation;
      if ((state !== "reserved" && state !== "dispatched") || !bound.stepwise) throw new Denied("attempt_unknown");
      this.#recheck(bound, now);
      if (generation < this.lowestUsable(handle)) throw new Denied("credential_revoked");
      const step = this.#next(bound.plan_digest!, now);
      const { grant } = step;
      const same =
        grant.principal.id === bound.principal.id && grant.principal.kind === bound.principal.kind && grant.project === bound.project && grant.environment === bound.environment &&
        grant.operation === asked.operation && (grant.body_digest === null ? asked.bodies.length === 0 : asked.bodies.includes(grant.body_digest)) && (asked.result === null || asked.result === grant.after_digest);
      if (!same) throw new Denied("step_mismatch");
      if (grant.epoch !== this.status().epoch) throw new Denied("epoch_stale");
      if (now >= grant.expires) throw new Denied("approval_expired");
      if (grant.before_digest !== asked.observed) throw new Denied("state_changed");
      if (state === "reserved") this.#db.prepare("UPDATE attempts SET state = 'dispatched' WHERE attempt = ?").run(attempt);
      this.#db.prepare("UPDATE steps SET state = 'sent', attempt = ?, newest = ?, beside = ? WHERE plan_digest = ? AND step = ?").run(attempt, asked.newest, asked.beside, bound.plan_digest, step.step);
      Object.assign(draft, { request_digest: digest([bound.plan_digest!, step.step]), response_digest: null, cost_microusd: grant.max_cost_microusd });
      return { ...step, state: "sent", attempt };
    });
  }

  /** Record what the policy itself saw of a step: that it is done, or that the provider refused it. */
  closeStep(planDigest: string, step: number, to: "done" | "failed", version: string | null = null): void {
    this.#decide(to === "done" ? "step_done" : "step_failed", (draft) => {
      const row = this.#member(planDigest)?.steps[step];
      if (!row || (row.state !== "sent" && row.state !== "unknown")) throw new Denied("attempt_unknown");
      this.#describe(draft, row.attempt!, this.#attempt(row.attempt!).bound);
      Object.assign(draft, { operation: row.grant.operation, outcome: to === "done" ? "succeeded" : "failed", request_digest: digest([planDigest, step]) });
      this.#closeStep(planDigest, step, to, version);
    }, { whileHalted: true });
  }
  #closeStep(planDigest: string, step: number, to: "done" | "failed", version: string | null): void {
    this.#db.prepare("UPDATE steps SET state = ?, version = ? WHERE plan_digest = ? AND step = ?").run(to, version, planDigest, step);
    const { release } = this.#releaseOf(planDigest);
    if (to === "failed") this.#end(release, "stop", "release_stopped");
    else if (this.#members("release", release).every((m) => m.steps.every((s) => s.state === "done"))) this.#end(release, "done", null);
  }

  /** The state of the attempt from the state of its steps. A step without a known result makes it unknown. */
  #settleSteps(attempt: string, planDigest: string, to: Final): Final {
    const mine = this.#steps(planDigest).filter((s) => s.attempt === attempt);
    for (const s of mine) if (s.state === "sent") this.#db.prepare("UPDATE steps SET state = 'unknown' WHERE plan_digest = ? AND step = ?").run(planDigest, s.step);
    if (mine.some((s) => s.state === "sent" || s.state === "unknown")) return "unknown";
    return mine.length === 0 ? to : mine.some((s) => s.state === "failed") ? "failed" : "succeeded";
  }

  /**
   * Settle an unknown step from a state that the policy itself has just read. `stateFor` gives that state with the names
   * that the plan uses. Neither state seen, or an upload, which no state shows: a person must look.
   */
  settleUnknown(resourceKey: string, stateFor: (planDigest: string) => { readonly state: string | null; readonly newest: string | null; readonly beside: string | null } | null): "applied" | "not_applied" | null {
    this.recover(false, resourceKey); // Its process may have died, and then nobody else says that the result is unknown.
    const row = this.#db.prepare("SELECT attempt FROM attempts WHERE resource_key = ? AND change = 1 AND state = 'unknown'").get(resourceKey);
    if (!row) return null;
    const attempt = String(row.attempt);
    const { bound, lease } = this.#attempt(attempt);
    if (!bound.stepwise || Math.max(this.#read() ?? 0, this.status().last_time) < lease + SETTLE_SECONDS) return null;
    const planDigest = bound.plan_digest!;
    const step = this.#steps(planDigest).find((s) => s.attempt === attempt && s.state === "unknown");
    const look = stateFor(planDigest);
    const seen = look?.state ?? null;
    if (!step || seen === null || step.grant.before_digest === step.grant.after_digest) return null;
    // The old state may be back because someone undid the change. Only the same newest deployment shows that nothing happened.
    const { newest } = this.#db.prepare("SELECT newest FROM steps WHERE plan_digest = ? AND step = ?").get(planDigest, step.step)!;
    const untouched = seen === step.grant.before_digest && newest !== null && newest === look!.newest;
    // The wanted state together with another change is no clear answer.
    const result = seen === step.grant.after_digest && look!.beside === step.beside ? "applied" : untouched ? "not_applied" : null;
    if (result === null) return null;
    this.#decide("reconciled", (draft) => {
      if (this.#attempt(attempt).state !== "unknown") throw new Denied("attempt_unknown");
      this.#describe(draft, attempt, bound);
      Object.assign(draft, { response_digest: seen, outcome: result === "applied" ? "succeeded" : "failed" });
      this.#db.prepare("UPDATE attempts SET state = ?, reason = 'reconciled' WHERE attempt = ?").run(draft.outcome, attempt);
      this.#closeStep(planDigest, step.step, result === "applied" ? "done" : "failed", null);
    }, { whileHalted: true });
    return result;
  }

  #status(release: { release: string; state: ReleaseState; reason: Reason | null; digest: string }): ReleaseStatus {
    const members = this.#members("release", release.release);
    return {
      // An open release may have lost its authority without anyone having asked for its next step yet.
      release_digest: release.digest, state: release.state, reason: release.state === "open" ? this.#ended(members, Math.max(this.#read() ?? 0, this.status().last_time)) : release.reason,
      parts: members.map((m) => ({
        plan_digest: m.plan_digest, resource_key: m.resource_key, approval_id: m.bound.approval_id!, reviewer: m.bound.reviewer!, approval_digest: m.bound.approval_digest!,
        expires: Math.min(m.bound.plan_expires!, m.bound.approval_expires!), principal: m.bound.principal, steps: m.steps,
      })),
    }; // prettier-ignore
  }
  /** Read-only: a release by one of its plans. */
  releaseStatus(planDigest: string): ReleaseStatus {
    return this.#status(this.#releaseOf(planDigest));
  }
  stepsOf(planDigest: string): readonly StepRow[] {
    return this.#steps(planDigest);
  }

  /** The plan behind a job handle, for a caller of the same project. A foreign handle looks like an invented one. */
  planOfJob(project: string, environment: Env, job: string): string {
    // A plan without steps has no release, only its attempt.
    const rows = this.#db.prepare("SELECT s.plan_digest FROM sequences s JOIN releases r ON r.release = s.release WHERE r.project = ? AND r.environment = ? UNION SELECT json_extract(bound, '$.plan_digest') FROM attempts WHERE project = ? AND environment = ? AND change = 1").all(project, environment, project, environment);
    const found = rows.map((r) => String(r.plan_digest)).find((d) => jobRef(d) === job);
    if (found === undefined) throw new Denied("resource_unknown");
    return found;
  }

  /** Refuse every step that was not sent yet. It only takes permission away, so it also works during a halt. */
  stopRelease(caller: Caller, planDigest: string): ReleaseStatus {
    return this.#decide("release_stopped", (draft) => {
      const member = this.#member(planDigest);
      if (!member) throw new Denied("attempt_unknown");
      Object.assign(draft, { chain: member.bound.project, environment: member.bound.environment, actor: caller.principal.id, task: caller.task, plan_digest: planDigest, approval_id: member.bound.approval_id });
      if (member.bound.principal.id !== caller.principal.id || member.bound.principal.kind !== caller.principal.kind) throw new Denied("operation_denied");
      this.#end(this.#releaseOf(planDigest).release, "stop", "release_stopped");
      return this.#status(this.#releaseOf(planDigest));
    }, { whileHalted: true });
  }

  /** An operator's signed statement that a stopped release needs no repair. It frees the environment. */
  closeRelease(envelope: unknown): void {
    this.#decide("release_closed", (draft, now) => {
      const { actor, body } = this.keyring.verify(envelope, "operator");
      draft.actor = actor;
      const c = CLOSURE(body);
      Object.assign(draft, { chain: c.project, environment: c.environment, request_digest: c.release_digest });
      const id = digest([c.project, c.environment, c.release_digest]);
      const why = this.#ended(this.#members("release", id), now);
      if (why) this.#end(id, "stop", why);
      if (Number(this.#db.prepare("UPDATE releases SET state = 'closed' WHERE release = ? AND state = 'held'").run(id).changes) !== 1) throw new Denied("attempt_unknown");
    }, { whileHalted: true });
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
      if (state !== "reserved" || bound.stepwise) throw new Denied("attempt_unknown");
      this.#recheck(bound, now);
      if (generation < this.lowestUsable(handle)) throw new Denied("credential_revoked");
      if (bound.before_digest !== null && observed !== bound.before_digest) throw new Denied("state_changed");
      this.#db.prepare("UPDATE attempts SET state = 'dispatched' WHERE attempt = ?").run(attempt);
    });
  }

  /** For the provider adapter between steps, and for the last look before data leaves. Null means: go on.
   * Without a credential it answers for work that has not contacted the provider. */
  stillAuthorized(attempt: string, handle: string | null, generation = 0): Reason | null {
    const reason = this.#look(attempt, handle, generation);
    // A look leaves no event. When it refuses, its time is kept, or the same attempt could go on after the clock went back.
    const now = reason === null ? null : this.#read();
    try {
      if (now !== null) this.#db.prepare("UPDATE control SET last_time = ? WHERE last_time < ?").run(now, now);
    } catch {
      // Another process holds the file. The refusal stands, and the next decision of this process stores the time.
    }
    return reason;
  }
  #look(attempt: string, handle: string | null, generation: number): Reason | null {
    try {
      const control = this.status();
      if (control.halted) return "halted";
      const { state, bound } = this.#attempt(attempt);
      if (state !== (handle === null ? "reserved" : "dispatched")) return "attempt_unknown";
      this.#recheck(bound, Math.max(this.#clock(), control.last_time, this.#seen));
      if (bound.stepwise && !["open", "done"].includes(this.#releaseOf(bound.plan_digest!).state)) return "release_stopped";
      return handle !== null && generation < this.lowestUsable(handle) ? "credential_revoked" : null;
    } catch (error) {
      return codeOf(error);
    }
  }

  /** Record the one terminal state of an attempt, or that its effect is unknown. Works during a halt. */
  finish(attempt: string, wanted: Final, result: { reason?: Reason; status?: number | null; cost?: number; evidence?: Json; keepDays?: number } = {}): { event: string; evidence: string | null } {
    return this.#decide("finished", (draft, now) => {
      const { state, bound, reserved } = this.#attempt(attempt);
      this.#describe(draft, attempt, bound);
      const to = bound.stepwise ? this.#settleSteps(attempt, bound.plan_digest!, wanted) : wanted;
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
   * `all` also ends attempts whose deadline is not over. Only a restore may ask for it: nobody works on its copy.
   * With `resourceKey`, only the attempts on that resource. */
  recover(all = false, resourceKey: string | null = null): { cancelled: number; unknown: number; failed: number } {
    const out = { cancelled: 0, unknown: 0, failed: 0 };
    const now = Math.max(this.#read() ?? 0, this.status().last_time);
    for (const row of this.#db.prepare("SELECT attempt, state, change FROM attempts WHERE state IN ('reserved','dispatched') AND lease_until < ? AND (? IS NULL OR resource_key = ?)").all(all ? Number.MAX_SAFE_INTEGER : now, resourceKey, resourceKey)) {
      try {
        if (row.state === "reserved") {
          this.finish(String(row.attempt), "cancelled", { reason: "internal" });
          out.cancelled++;
        } else {
          // A read has no effect to be unsure about.
          this.finish(String(row.attempt), row.change === 1 ? "unknown" : "failed", { reason: "internal" });
          const to = this.stateOf(String(row.attempt)); // The steps of an attempt may be known already.
          if (to !== "succeeded") out[to as "unknown" | "failed"]++;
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
      if (state !== "unknown" || bound.stepwise) throw new Denied("attempt_unknown");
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
      if (state !== "unknown" || bound.stepwise) throw new Denied("attempt_unknown");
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
      const step = bound.stepwise ? this.#steps(bound.plan_digest!).find((s) => s.attempt === finding.attempt && s.state === "unknown") : undefined;
      // The finding does not say which version an upload made, so no later step can name it. The release ends.
      if (step) this.#closeStep(bound.plan_digest!, step.step, finding.finding === "applied" && step.grant.operation !== UPLOAD ? "done" : "failed", null);
    });
  }

  /** What an attempt was admitted for, for its receipt. */
  boundOf(attempt: string): Bound {
    return this.#attempt(attempt).bound;
  }
  stateOf(attempt: string): string {
    return this.#attempt(attempt).state;
  }

  /** Digest of what an attempt was opened with. None of it changes later, and its admission names the digest. */
  #madeFor(attempt: string): string {
    return digest(this.#db.prepare("SELECT project, environment, principal, change, resource_key, idempotency_key, request_digest, reserved, lease_until, bound FROM attempts WHERE attempt = ?").get(attempt) as unknown as Json);
  }
  /** The same for a release: its cost, its plans and what each step may do. */
  #madeOf(release: string): string {
    const about = this.#db.prepare("SELECT project, environment, digest, cost, opened_at, repairs FROM releases WHERE release = ?").get(release);
    const plans = this.#db.prepare("SELECT plan_digest, position, resource_key, depends_on, bound FROM sequences WHERE release = ? ORDER BY plan_digest").all(release);
    const steps = this.#db.prepare("SELECT t.plan_digest, t.step, t.grant_body FROM steps t JOIN sequences s ON s.plan_digest = t.plan_digest WHERE s.release = ? ORDER BY t.plan_digest, t.step").all(release);
    return digest([about, plans, steps] as unknown as Json);
  }

  /** Attempts per state, to compare with the audit chain. */
  attempts(): { attempt: string; project: string; state: string }[] {
    return this.#db.prepare("SELECT attempt, project, state FROM attempts ORDER BY rowid").all().map((r) => ({ attempt: String(r.attempt), project: String(r.project), state: String(r.state) }));
  }

  /** The rows that a decision is read from, to compare them with the audit chain. */
  rows(): Record<"approvals" | "plans" | "steps" | "releases" | "claims" | "attempts" | "profiles" | "usage", Row[]> {
    const read = (query: string): Row[] => this.#db.prepare(query).all() as unknown as Row[];
    return {
      approvals: read("SELECT project, approval_id, digest, body, reviewer, used_by FROM approvals"),
      plans: read("SELECT r.project, s.release, s.plan_digest, json_extract(s.bound, '$.approval_id') AS approval_id FROM sequences s JOIN releases r ON r.release = s.release"),
      steps: read("SELECT s.release, t.plan_digest, t.step, t.state, t.attempt, json_extract(t.grant_body, '$.max_cost_microusd') AS cost FROM steps t JOIN sequences s ON s.plan_digest = t.plan_digest"),
      releases: read("SELECT release, project, environment, digest, state, repairs, cost, opened_at FROM releases").map((r) => ({ ...r, made: this.#madeOf(String(r.release)) })),
      claims: read("SELECT key, request_digest, state, response FROM claims"),
      attempts: read("SELECT project, environment, attempt, state FROM attempts").map((r) => ({ ...r, made: this.#madeFor(String(r.attempt)) })),
      profiles: read("SELECT project, environment, digest, body, epoch FROM profiles"),
      usage: read("SELECT project, environment, day, calls, cost FROM usage"),
    };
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
const DAY = 86_400;
const day = (now: number): number => Math.floor(now / DAY);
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
const made = new Map<string, string>();
function objectsOf(schema: string): string {
  let known = made.get(schema);
  if (known === undefined) {
    const db = new DatabaseSync(":memory:");
    db.exec(schema);
    known = objects(db);
    db.close();
    made.set(schema, known);
  }
  return known;
}
/** Tables of the versions before this one that `migrate` can read, by the wave that made them. */
const EARLIER: Readonly<Record<string, string>> = { "wave-4": SCHEMA.replace("newest TEXT, beside TEXT,", "newest TEXT,") };
export type LedgerFormat = "current" | "wave-4" | "unknown";
/**
 * What the tables of a file say about the version that made it. It says nothing about whether the content is sound, and
 * `unknown` can be an older version, a newer one, or damage.
 */
export function formatOf(db: DatabaseSync): LedgerFormat {
  const mine = objects(db);
  if (mine === objectsOf(SCHEMA)) return "current";
  return (Object.keys(EARLIER).find((name) => mine === objectsOf(EARLIER[name]!)) as LedgerFormat | undefined) ?? "unknown";
}
/** An empty file with the present tables, for `migrate` alone. */
export const createTables = (db: DatabaseSync): void => db.exec(SCHEMA);
