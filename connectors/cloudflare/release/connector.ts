// Session D's tools behind Session A's connector: plan, validate, apply, deploy, roll back, and look at or stop a job.
//
// One release is one plan of `plans/plan.ts` and one job of the engine. Each changed resource gets a document of Session
// B's policy and an approval of its own. A call works on one resource and does as much as its approval, the gateway and
// the health check allow. The receipts of the engine say where the next call goes on, also in a new process.
import { ConnectorError, REASONS } from "../index.ts";
import type { Coverage, HandlerAnswer, HandlerScope, Json, PlanPort, Reason, ToolHandlers, ToolName } from "../index.ts";
import { canonical, digest, later, Refusal, same, sha256 } from "../plans/core.ts";
import type { JsonObject } from "../plans/core.ts";
import { compilePlan, intact } from "../plans/plan.ts";
import type { ChangePlan, Inventory, PlannedChange, PlanRequest } from "../plans/plan.ts";
import { validatePlan } from "../plans/validate.ts";
import type { HostPolicy, Preflight } from "../plans/validate.ts";
import { checkApproval, operationOf } from "./approval.ts";
import type { Approval, Authority } from "./approval.ts";
import { haltJob, readJob, runJob, runLive, scopeOf, stepsOf } from "./engine.ts";
import type { Budget, Ports, Report } from "./engine.ts";
import { familyOf } from "./families.ts";
import { Journal } from "./journal.ts";
import type { Receipt, Store } from "./journal.ts";
import { bodyDigest, deploymentBody, GatewayProvider, handle, servingDigest, settingDigest, UPLOADED, versionRef } from "./live.ts";
import type { Origins, Serving } from "./live.ts";
import { identityOf, treeDigest } from "./manifest.ts";
import type { Built, Identity } from "./manifest.ts";
import type { RestoreGate } from "./restore.ts";
import { VERSION_EVIDENCE } from "./evidence.ts";
import type { VersionEvidence } from "./evidence.ts";
import type { Provider, Step } from "./provider.ts";
import { uploadBody } from "./upload.ts";
import type { Kept } from "./upload.ts";

export { servingDigest, versionRef };

/** What the host has on record about the one valid approval of a document. Session B checked its signature. */
export interface Recorded extends Pick<Approval, "approvalId" | "nonce" | "epoch" | "maxCostMicrousd" | "issuedAt" | "expiresAt"> {
  readonly reviewer: string;
}
export interface Approvals {
  /** The newest approval of a plan, or the one with this name. Only an approval of this very plan may come back. */
  find(planDigest: string, approvalId?: string): Recorded | null;
  revoked(approvalId: string): boolean;
  epoch(): number;
  halted(): string | null;
}
/** What the host knows about this project in Session B's terms. */
export interface Site {
  readonly profileDigest: string;
  readonly resourceKey: (ref: string) => string;
  /** The `--env` of the build, or null for the top level of the configuration. */
  readonly target: string | null;
}
export interface Host {
  readonly store: Store;
  readonly clock: () => string;
  /** The newest snapshot of Session C. The resource of a call is read again in that call. */
  readonly inventory: Inventory;
  readonly policy: HostPolicy;
  readonly budget: Budget;
  readonly approvals: Approvals;
  readonly site: Site;
  /** The checks to run, given the versions that were found healthy. The names are what `cf_validate` reports. */
  readonly preflights: (knownGood: ReadonlyMap<string, Identity>) => Readonly<Record<string, Preflight>>;
  /** A release is over before its last step. Once the call is back, the host ends it in Session B's ledger as well. */
  readonly ended: (planDigest: string) => void;
  /** For a host that can put its store back from a backup. Its witness must not be a part of that backup. */
  readonly gate?: RestoreGate;
}
/** What belongs to a plan and is not in it. */
export interface Extras {
  readonly built?: readonly Built[];
  /** What the new versions have to answer on `/health`. */
  readonly identity?: Identity | null;
  /** The stopped job that this plan repairs. */
  readonly recovers?: string | null;
}
export interface Part {
  readonly planDigest: string;
  readonly ref: string;
  /** Null unless the part deploys a Worker. */
  readonly bundleDigest: string | null;
  readonly jobRef: string;
}
interface Entry extends Part {
  readonly document: JsonObject;
  readonly body: Json;
  readonly plan: ChangePlan;
  readonly position: number;
  readonly identity: Identity | null;
  readonly recovers: string | null;
  /** The parts of the release in their order, this one included. */
  readonly release: readonly string[];
}

const LEASE_SECONDS = 40; // The longest call of Session A, and the time it keeps for closing.
const SAFE = new Set(Object.keys(REASONS));
/** Blockers that say the account moved on, so a new plan is the way forward. Any other one refuses the next plan as well. */
const MOVED = new Set([
  "already_exists", "target_missing", "alias_changed", "remote_changed", "dependency_changed", "other_owner", "plan_expired", "newest_upload_from_elsewhere", "serving_unknown", "name_in_use",
  "migration_history_diverged", "rollback_already_active", "rollback_version_changed", "ruleset_version_differs", "operator_group_changed", "foreign_rule_changed", "secret_changed_since", "split_in_progress",
]);
const reasonOf = (code: string, otherwise: Reason): Reason => (SAFE.has(code) ? (code as Reason) : otherwise);

const deploysWorker = (change: PlannedChange): boolean => change.kind === "worker" && change.action === "deploy";
const releaseDigest = (plan: ChangePlan, identity: Identity | null): string =>
  plan.changes.some(deploysWorker) ? digest({ plan: plan.planDigest, identity }) : plan.planDigest;

export class ReleaseBook {
  readonly #host: Host;
  readonly #journal: Journal;
  readonly #entries = new Map<string, Entry>();
  readonly #drafts = new Map<string, { readonly request: Omit<PlanRequest, "createdAt" | "expiresAt">; readonly seconds: number; readonly extras: Extras; parts: readonly Part[] }>();

  constructor(host: Host) {
    this.#host = host;
    this.#journal = new Journal(host.store);
    host.gate?.watch(this.#journal, host.clock());
  }

  // Plans ------------------------------------------------------------------------------------------------------------

  /** One document for each change. Each of them commits to the whole release, so none can be used in another one. */
  publish(plan: ChangePlan, extras: Extras = {}): readonly Part[] {
    intact(plan);
    const { site } = this.#host;
    const deploys = plan.changes.some(deploysWorker);
    const identity = deploys ? identityOf({ ok: true, release: extras.identity }) : null;
    if (deploys && identity === null) throw new Refusal("artifact_differs", "this release has no exact build identity");
    const recovers = extras.recovers ?? null;
    const repairs = recovers === null ? null : this.#policyRelease(recovers);
    const release = { digest: releaseDigest(plan, identity), resource_keys: plan.changes.map((change) => site.resourceKey(change.ref)) };
    const made = plan.changes.map((change, position): Omit<Entry, "release"> => {
      const { operation, kind, artifact, version, steps, desired, body } = this.#shape(plan, change, extras);
      const document: JsonObject = {
        contract: "gefi.cloudflare.plan.v2", project: plan.project, environment: plan.environment, profile_digest: site.profileDigest,
        operation, kind, ref: change.ref, resource_key: site.resourceKey(change.ref), base_state_digest: steps[0]!["state_digest"]!,
        artifact_digest: artifact, max_cost_microusd: change.estimate?.microusd ?? 0, created_at: plan.createdAt, expires_at: plan.expiresAt,
        desired_state_digest: desired, version_ref: version, recovers: repairs, steps,
        release: { ...release, position, depends_on: plan.changes.slice(0, position).map((_, index) => index) },
      };
      const planDigest = digest(document);
      return { planDigest, ref: change.ref, bundleDigest: artifact, jobRef: handle("job", planDigest), document, body, plan, position, identity, recovers };
    });
    if (deploys) {
      const key = `releaseidentities/${plan.planDigest}`;
      if (!this.#host.store.putOnce(key, release.digest) && this.#host.store.get(key) !== release.digest) {
        throw new Refusal("artifact_differs", "this plan already names another build identity");
      }
    }
    const parts = made.map((item) => item.planDigest);
    for (const item of made) {
      const entry: Entry = { ...item, release: parts };
      const { store } = this.#host;
      // Not in canonical form: the digest of a request covers its bytes, and with them the order of its keys.
      store.putOnce(`book/${entry.planDigest}`, JSON.stringify(entry));
      store.putOnce(`handles/${entry.jobRef.slice(4)}`, entry.planDigest);
      this.#entries.set(entry.planDigest, entry);
    }
    return made.map(({ planDigest, ref, bundleDigest, jobRef }) => ({ planDigest, ref, bundleDigest, jobRef }));
  }

  /** Policy names the build-bound release. The engine names the job that owns the environment. */
  #policyRelease(job: string): string {
    return this.#host.store.get(`releaseidentities/${job}`) ?? job;
  }

  /** The exact requests of one change, in Session B's terms. */
  #shape(plan: ChangePlan, change: PlannedChange, { built = [], identity = null }: Extras) {
    const before = change.expected;
    const cost = change.estimate?.microusd ?? 0;
    const step = (operation: string, state_digest: string, body: Json, traffic: readonly Serving[] | null, first: boolean): JsonObject =>
      ({ operation, state_digest, body_digest: bodyDigest(body), traffic: traffic as unknown as Json, max_cost_microusd: first ? cost : 0 });
    if (change.kind === "worker" && change.action === "rollback") {
      const { worker, version } = change.desired as { worker: string; version: string };
      const active = (before!.state as unknown as { active: readonly Serving[] }).active;
      const next = [{ version, percent: 100 }];
      return {
        operation: "rollback", kind: "worker", artifact: null, version, body: null, desired: servingDigest(worker, next),
        steps: [step("workers.deployments.create", servingDigest(worker, active), deploymentBody(next), next, true)],
      };
    }
    if (change.kind === "worker" && change.action === "deploy") {
      const desired = change.desired as unknown as { worker: string; sourceSha?: string; bundleDigest: string; configDigest: string; traffic: readonly number[]; bindings: Json };
      const files = built.find((item) => item.worker === desired.worker);
      if (files === undefined || treeDigest(files.bundle) !== desired.bundleDigest || sha256(files.config) !== desired.configDigest) throw new Refusal("artifact_differs", "these are not the bytes of the plan");
      if (identity === null || identity.manifest_digest !== plan.artifactDigest ||
        (desired.sourceSha !== undefined && desired.sourceSha !== identity.source_sha)) throw new Refusal("artifact_differs", "this is not the release of the plan");
      const { active } = before!.state as unknown as { active: readonly Serving[] };
      const current = this.#host.inventory.versions(change.ref).find((item) => item.version === active[0]!.version);
      if (current === undefined || !same(current.bindings as unknown as Json, desired.bindings)) throw new Refusal("binding_change_unsupported", "this path takes the bindings over from the version in use");
      const body = uploadBody(files, this.#host.site.target, desired.bindings, before!.state as unknown as Kept);
      const shares = desired.traffic.map((percent): readonly Serving[] =>
        (percent === 100 ? [{ version: UPLOADED, percent }] : [{ version: UPLOADED, percent }, { version: active[0]!.version, percent: 100 - percent }]));
      const states = [active, active, ...shares].map((item) => servingDigest(desired.worker, item));
      return {
        operation: "deploy", kind: "worker", artifact: desired.bundleDigest, version: null, body, desired: states.at(-1)!,
        steps: [step("workers.versions.create", states[0]!, body, null, true), ...shares.map((share, index) => step("workers.deployments.create", states[index + 1]!, deploymentBody(share), share, false))],
      };
    }
    const family = familyOf(change);
    const desired = change.desired as JsonObject;
    const body = family.body(desired);
    const now = before!.state as JsonObject;
    const covered = Object.fromEntries(Object.keys(desired).map((name) => [name, now[name]!]));
    return {
      operation: family.operation, kind: family.kind, artifact: null, version: null, body: null, desired: settingDigest(change.kind, desired),
      steps: [step(family.sends, settingDigest(change.kind, covered), body, null, true)],
    };
  }

  /**
   * The host puts the wanted state of a change here, and `cf_plan` can then name it by its digest. A caller never sends
   * the state itself. All changes of one draft become one release.
   */
  draft(request: Omit<PlanRequest, "createdAt" | "expiresAt">, seconds: number, extras: Extras = {}): readonly { readonly ref: string; readonly action: string; readonly desiredDigest: string; readonly baseDigest: string }[] {
    const lines = request.changes.map((change) => ({ ref: change.ref, action: change.action, desiredDigest: digest(change.desired), baseDigest: change.baseDigest ?? digest(null) }));
    const draft = { request, seconds, extras, parts: [] };
    for (const line of lines) this.#drafts.set(digest({ project: request.project, environment: request.environment, ...line }), draft);
    return lines;
  }

  #find(planDigest: string): Entry | null {
    const known = this.#entries.get(planDigest);
    if (known !== undefined) return known;
    const text = this.#host.store.get(`book/${planDigest}`);
    if (text === null) return null;
    const entry = JSON.parse(text) as Entry;
    intact(entry.plan);
    if (!this.#whole(entry, planDigest)) throw new Refusal("journal_damaged", "a stored plan is not the one its digest names");
    this.#entries.set(planDigest, entry);
    return entry;
  }

  /**
   * What is used has to be what was approved, also after it was read from a disk. The digest names the document, and
   * everything else in the entry has to follow from the document or from the plan that it commits to.
   */
  #whole({ document, body, plan, position, identity, recovers, release, ref, bundleDigest, jobRef }: Entry, planDigest: string): boolean {
    if (digest(document) !== planDigest) return false;
    const [first] = document["steps"] as readonly JsonObject[];
    const part = document["release"] as JsonObject;
    const change = plan.changes[position];
    const deploys = change?.action === "deploy" && change.kind === "worker";
    return part["digest"] === releaseDigest(plan, identity) && part["position"] === position && change?.ref === ref && document["ref"] === ref
      && this.#policyRelease(plan.planDigest) === part["digest"]
      && document["recovers"] === (recovers === null ? null : this.#policyRelease(recovers)) && document["artifact_digest"] === bundleDigest && jobRef === handle("job", planDigest)
      && (deploys ? body !== null && first!["body_digest"] === bodyDigest(body) && identity?.manifest_digest === plan.artifactDigest : body === null)
      && release.length === plan.changes.length && release[position] === planDigest && release.every((item, index) => {
        const other = item === planDigest ? null : this.#host.store.get(`book/${item}`);
        if (item === planDigest) return index === position;
        const theirs = other === null ? null : (JSON.parse(other) as Entry).document;
        return theirs !== null && digest(theirs) === item && same(theirs["release"], { ...part, position: index, depends_on: Array.from({ length: index }, (_, before) => before) });
      });
  }

  /** What a reviewer signs. */
  document(planDigest: string): JsonObject | null {
    return this.#find(planDigest)?.document ?? null;
  }

  /** For Session A, which hands the document to the policy. */
  readonly plans: PlanPort = {
    get: async (context, planDigest) => {
      const document = this.document(planDigest);
      return document?.["project"] === context.project ? document : null;
    },
  };

  /**
   * Whether a call for this part may begin. A call that comes too early or too late is refused before the provider is
   * asked anything, and its approval stays good for the next one.
   */
  #ready(entry: Entry, approvalRef: string): void {
    this.#awake();
    if (this.#receipts(entry).some((item) => item.to === "dispatched" && item.change === entry.ref)) return;
    const report = readJob(entry.plan, this.#ports(entry, NOBODY));
    if (this.#host.gate?.outdated(entry.plan) === "plan_from_before_restore" && report?.state !== "verified") throw new ConnectorError("source_changed");
    if (report !== null && ["failed", "halted", "recovering"].includes(report.state)) throw new ConnectorError(this.#over(entry));
    const holder = this.#journal.holder(scopeOf(entry.plan));
    if (holder !== null && holder !== entry.plan.planDigest && holder !== entry.recovers) throw new ConnectorError("in_progress");
    const authority = this.#authority(entry, approvalRef);
    const now = this.#host.clock();
    if (entry.release.some((item) => typeof checkApproval({ part: item }, entry.plan, authority, now) === "string" && !this.#confirmed(entry, item))) throw new ConnectorError("approval_required");
    if (!entry.release.slice(0, entry.position).every((item) => this.#confirmed(entry, item))) throw new ConnectorError("in_progress");
  }

  /** After a restore nothing goes on, not even reading for a job, until the store was compared with the world. */
  #awake(): void {
    if ((this.#host.gate?.closed() ?? null) !== null) throw new ConnectorError("dependency_failed");
  }

  #validate(entry: Entry) {
    const { inventory, policy, clock } = this.#host;
    return validatePlan(entry.plan, inventory, policy, clock(), [...Object.values(this.#host.preflights(this.knownGood())), this.#inherits]);
  }
  /** The call that uploads checks this again with what the provider says then. */
  readonly #inherits: Preflight = (change, _plan, inventory) => {
    if (change.kind !== "worker" || change.action !== "deploy") return []; // Only Workers have uploads to ask about.
    const [newest] = inventory.versions(change.ref);
    if (newest === undefined) return ["version_evidence_missing"];
    const active = (inventory.observe(change.ref)?.state as { active?: readonly { version: string }[] } | undefined)?.active ?? [];
    return active.some((item) => this.#origins.of(item.version) !== this.#origins.of(newest.version)) ? ["newest_upload_from_elsewhere"] : [];
  };
  readonly #origins: Origins = {
    of: (version) => {
      let at = version;
      for (let next = this.#host.store.get(`origins/${sha256(at)}`); next !== null; next = this.#host.store.get(`origins/${sha256(at)}`)) at = next;
      return at;
    },
    note: (version, from) => { this.#host.store.putOnce(`origins/${sha256(version)}`, from); },
  };

  // The engine -------------------------------------------------------------------------------------------------------

  /** The host's records in the shape that the engine checks. The engine asks again before every single command. */
  #authority(entry: Entry, approvalRef?: string): Authority {
    const { approvals, store } = this.#host;
    return {
      verify: (envelope) => {
        const { part } = envelope as { part: string };
        const change = entry.plan.changes[entry.release.indexOf(part)];
        const found = change === undefined ? null : approvals.find(part, part === entry.planDigest ? approvalRef : undefined);
        if (change === undefined || found === null) return null;
        // The document names all of this, and the approval names the document. Only a signed approval gets into the host's records.
        const { plan, recovers } = entry;
        const { reviewer, ...terms } = found;
        const payload: Approval = {
          contract: "gefi.cloudflare.approval.d2", planDigest: plan.planDigest, target: change.ref, operation: operationOf(change), baseDigest: change.expected?.digest ?? null,
          desiredDigest: change.desiredDigest, artifactDigest: plan.artifactDigest, project: plan.project, environment: plan.environment, account: plan.account, capability: change.capability, recovers, ...terms,
        };
        return { principal: reviewer, kind: "human", capabilities: [change.capability], payload };
      },
      revoked: (id) => approvals.revoked(id),
      epoch: () => approvals.epoch(),
      halted: () => approvals.halted() ?? (store.get(`stops/${entry.plan.planDigest}`) === null ? null : "stopped_by_person"),
    };
  }
  #ports<P>(entry: Entry, provider: P, approvalRef?: string): Omit<Ports, "provider"> & { readonly provider: P } {
    const { policy, budget, clock, gate } = this.#host;
    const knownGood = this.knownGood();
    return { provider, journal: this.#journal, authority: this.#authority(entry, approvalRef), budget, clock, policy, preflights: Object.values(this.#host.preflights(knownGood)), release: entry.identity, knownGood, fence: gate };
  }
  #receipts(entry: Entry): readonly Receipt[] {
    return this.#journal.read(entry.plan.planDigest);
  }
  /** Every step of this part was read back and, where that applies, found healthy. */
  #confirmed(entry: Entry, part: string): boolean {
    const ref = entry.plan.changes[entry.release.indexOf(part)]!.ref;
    const last = stepsOf(entry.plan).findLastIndex((step) => step.change === ref);
    return this.#receipts(entry).some((item) => item.facts["confirmedStep"] === last);
  }
  #uploaded(entry: Entry): string | null {
    const found = this.#receipts(entry).find((item) => item.change === entry.ref && typeof item.facts["version"] === "string");
    return (found?.facts["version"] as string | undefined) ?? null;
  }
  async #leased<T>(entry: Entry, work: (until: string) => T | Promise<T>): Promise<T> {
    const now = this.#host.clock();
    const until = later(now, LEASE_SECONDS);
    const release = this.#journal.lease(entry.plan.planDigest, now, until);
    if (release === null) throw new ConnectorError("in_progress");
    try {
      return await work(until);
    } finally {
      release();
    }
  }

  /** Runs the job as far as this call may take it. */
  async #run({ planDigest, approvalRef }: { readonly planDigest: string; readonly approvalRef: string }, scope: HandlerScope, fits: (change: PlannedChange) => boolean): Promise<{ entry: Entry; report: Report; sent: number }> {
    const entry = this.#find(planDigest);
    if (entry === null || entry.document["project"] !== scope.context.project) throw new ConnectorError("plan_changed");
    const change = entry.plan.changes[entry.position]!;
    if (!fits(change)) throw new ConnectorError("unsupported_operation");
    const target = scope.resolve(entry.ref);
    const kind = change.kind === "worker" ? "worker" : familyOf(change).target;
    if (target === undefined || target.kind !== kind || target.env !== entry.plan.environment) throw new ConnectorError("resource_not_assigned");
    if (change.kind === "worker" && target.nativeId !== (change.expected!.state as JsonObject)["worker"]) throw new ConnectorError("resource_not_assigned");
    // The receipts have to name the approval that the policy has just used. There can be several valid ones for one plan.
    if (this.#host.approvals.find(planDigest, approvalRef)?.approvalId !== approvalRef) throw new ConnectorError("approval_mismatch");
    this.#ready(entry, approvalRef);
    return this.#leased(entry, async (until) => {
      const provider = new GatewayProvider({ scope, target, change, inventory: this.#host.inventory, upload: entry.body, uploaded: this.#uploaded(entry), origins: this.#origins });
      await provider.refresh(entry.ref);
      const may = (step: Step): string | null => {
        if (step.change !== entry.ref) return "next_change";
        if (this.#host.clock() >= until) return "lease_expired";
        return step.kind === "traffic" && provider.sent.has("workers.deployments.create") ? "next_call" : null;
      };
      const report = await runLive(entry.plan, entry.release.map((part) => ({ part })), this.#ports(entry, provider, approvalRef), may);
      this.#finished(entry, report);
      return { entry, report, sent: provider.sent.size };
    });
  }

  /** Why a job of this plan is over: a rule refused it, or something changed. Validation names the rule. */
  #over(entry: Entry): Reason {
    const listed = this.#receipts(entry).findLast((item) => Array.isArray(item.facts["blockers"]))?.facts["blockers"] as readonly (string | { readonly code: string })[] | undefined;
    if (listed === undefined || listed.length === 0) return "source_changed";
    return listed.some((item) => MOVED.has(typeof item === "string" ? item : item.code)) ? "source_changed" : "policy_denied";
  }

  /** Turns a job that did not go well into the one reason that Session A may show. The receipts keep the exact one. */
  #refuse(entry: Entry, report: Report, sent: number): void {
    if (["failed", "halted", "unknown_effect"].includes(report.state)) {
      if (report.unresolved.length > 0) throw new ConnectorError("mutation_outcome_unknown");
      throw new ConnectorError(report.state === "halted" ? "scope_revoked" : reasonOf(report.reason, this.#over(entry)));
    }
    if (report.waiting === "readback_unavailable") throw new ConnectorError(sent > 0 ? "mutation_outcome_unknown" : "provider_unavailable");
    if (sent === 0 && !this.#confirmed(entry, entry.planDigest)) throw new ConnectorError(report.state === "awaiting_approval" ? "approval_required" : "in_progress");
  }

  #finished(entry: Entry, report: Report): void {
    if (["failed", "halted"].includes(report.state)) this.#host.ended(entry.planDigest);
    this.#describe(entry);
    this.#remember(entry, report);
  }
  /** What each upload holds, also when it was never found healthy: the way back from a bad version leads past it. */
  #describe(entry: Entry): void {
    if (entry.identity === null) return;
    for (const item of this.#receipts(entry)) {
      const version = item.facts["version"];
      const change = entry.plan.changes.find((one) => one.ref === item.change);
      if (typeof version !== "string" || change?.action !== "deploy") continue;
      const { bundleDigest, configDigest, lifecycleDigest, bindings, databases } = change.desired as unknown as VersionEvidence;
      this.#host.store.putOnce(`evidence/${sha256(version)}`, canonical({
        contract: VERSION_EVIDENCE, version, ref: change.ref, bundleDigest, configDigest, lifecycleDigest, bindings, databases,
        origin: this.#origins.of(version), sourceSha: entry.identity.source_sha, manifestDigest: entry.identity.manifest_digest, plan: entry.plan.planDigest,
      }));
      // The record of the upload stays, because the way back leads past it. That it answered otherwise is said beside it.
      if (this.#receipts(entry).some((one) => one.reason === "version_mismatch" && one.change === item.change)) {
        this.#host.store.putOnce(`contradicted/${sha256(version)}`, canonical({ version }));
      }
    }
  }
  /** A version is good for a rollback once the whole job that brought it was verified. */
  #remember(entry: Entry, report: Report): void {
    if (report.state !== "verified" || entry.identity === null) return;
    for (const item of this.#receipts(entry)) {
      const version = item.facts["version"];
      if (typeof version === "string") this.#host.store.putOnce(`good/${sha256(version)}`, canonical({ version, identity: entry.identity } as unknown as Json));
    }
  }
  /** What a version holds, for the inventory. Only for versions that this connector uploaded. It does not say that one is good. */
  versionEvidence(version: string): VersionEvidence | null {
    const text = this.#host.store.get(`evidence/${sha256(version)}`);
    if (text === null) return null;
    const contradicted = this.#host.store.get(`contradicted/${sha256(version)}`) !== null;
    return { ...(JSON.parse(text) as VersionEvidence), ...(contradicted ? { contradicted } : {}) };
  }
  knownGood(): ReadonlyMap<string, Identity> {
    const { store } = this.#host;
    return new Map(store.list("good").map((name) => {
      const { version, identity } = JSON.parse(store.get(`good/${name}`)!) as { version: string; identity: Identity };
      return [version, identity];
    }));
  }
  /** For versions that were released before this connector existed. The host has asked them for their identity itself. */
  trust(version: string, identity: Identity): void {
    this.#host.store.putOnce(`good/${sha256(version)}`, canonical({ version, identity } as unknown as Json));
  }

  /**
   * What the version of this part answered on `/health`. The host asks it, as often as it likes, and passes on one final
   * answer. A wrong one ends the release: the way back is a rollback with an approval of its own.
   */
  async confirm(planDigest: string, body: unknown): Promise<string> {
    const entry = this.#find(planDigest);
    if (entry === null) return "not_deployed";
    const last = this.#receipts(entry).at(-1);
    if (last?.facts["awaitsHealth"] !== true || last.change !== entry.ref) return this.#confirmed(entry, planDigest) ? "match" : "not_deployed";
    return this.#leased(entry, () => {
      const { inventory } = this.#host;
      const report = runJob(entry.plan, [], this.#ports(entry, { ...NOBODY, observe: (ref) => inventory.observe(ref), health: () => body }), () => "next_call");
      this.#finished(entry, report);
      if (["failed", "halted"].includes(report.state)) return report.reason;
      if (this.#confirmed(entry, planDigest) || report.waiting === "next_call") return "match";
      return report.waiting ?? "not_deployed";
    });
  }

  /**
   * Finishes a change whose effect needs time, such as a DNS record that resolvers may still hold. The host calls it
   * after that time and after it took a new snapshot. It compares and sends nothing.
   */
  async settle(planDigest: string): Promise<string> {
    const entry = this.#find(planDigest);
    if (entry === null) return "not_applied";
    const last = this.#receipts(entry).at(-1);
    if (last?.reason !== "answered" || last.change !== entry.ref || entry.plan.changes[entry.position]!.action === "deploy") return this.#confirmed(entry, planDigest) ? "match" : "not_applied";
    return this.#leased(entry, () => {
      const { inventory } = this.#host;
      const report = runJob(entry.plan, [], this.#ports(entry, { ...NOBODY, observe: (ref) => inventory.observe(ref) }), () => "next_call");
      this.#finished(entry, report);
      return report.waiting ?? (report.state === "failed" ? report.reason : "match");
    });
  }

  /** For a person at the host. It also stops a release that has not begun, which Session B's ledger does not know yet. */
  stop(planDigest: string): void {
    const entry = this.#find(planDigest);
    if (entry === null) throw new Refusal("plan_unknown", "there is no such plan");
    this.#stop(entry);
  }
  #stop(entry: Entry): void {
    const { store, clock, ended, gate } = this.#host;
    const now = clock();
    store.putOnce(`stops/${entry.plan.planDigest}`, now);
    if ((gate?.closed() ?? null) !== null) return ended(entry.planDigest); // The mark is enough. Nothing else is written now.
    // A call that is still at work sees the mark before its next command. Otherwise the job ends here.
    const release = this.#journal.lease(entry.plan.planDigest, now, later(now, LEASE_SECONDS));
    if (release !== null) {
      try {
        haltJob(entry.plan, this.#ports(entry, NOBODY), "stopped_by_person");
      } finally {
        release();
      }
    }
    ended(entry.planDigest);
  }

  /** The state of the whole release, for the host. */
  report(planDigest: string): Report | null {
    const entry = this.#find(planDigest);
    if (entry === null) return null;
    this.#describe(entry); // A process that ended right after an upload has not done this.
    return readJob(entry.plan, this.#ports(entry, NOBODY));
  }

  /** The last page of the file on one change: what was approved, what was seen, what was sent, and what came of it. */
  evidence(planDigest: string): JsonObject | null {
    const entry = this.#find(planDigest);
    const report = this.report(planDigest);
    if (entry === null || report === null) return null;
    const receipts = this.#receipts(entry);
    const mine = receipts.filter((item) => item.change === entry.ref);
    const approvals = (receipts.find((item) => item.to === "authorized")?.facts["approvals"] ?? []) as readonly JsonObject[];
    const steps = stepsOf(entry.plan).flatMap((step, index) => {
      if (step.change !== entry.ref) return [];
      const own = mine.filter((item) => item.step === index);
      const answered = own.find((item) => typeof item.facts["body"] === "string")?.facts;
      const confirmed = receipts.find((item) => item.facts["confirmedStep"] === index)?.facts["confirmed"] ?? null;
      return [{
        step: labelOf(step), sentAt: own.find((item) => item.to === "dispatched")?.at ?? null, before: own.find((item) => item.to === "dispatched")?.facts["before"] ?? null,
        operation: answered?.["operation"] ?? null, observed: answered?.["observed"] ?? null, body: answered?.["body"] ?? null, version: answered?.["version"] ?? null, readBack: confirmed,
      }];
    });
    const body: JsonObject = {
      contract: "gefi.cloudflare.change-evidence.d1", integration: "simulated", qualifies: false, planDigest, release: this.#policyRelease(entry.plan.planDigest),
      journalJob: entry.plan.planDigest, ref: entry.ref, operation: operationOf(entry.plan.changes[entry.position]!),
      artifactDigest: entry.bundleDigest, manifestDigest: entry.identity?.manifest_digest ?? null, sourceSha: entry.identity?.source_sha ?? null,
      approval: approvals.find((item) => item["target"] === entry.ref) ?? null, steps, state: report.state, reason: report.reason, complete: this.#confirmed(entry, planDigest),
      unresolved: report.unresolved, claims: { ...report.claims }, receipts: report.receipts, head: report.head,
    };
    return { ...body, digest: digest(body) };
  }

  // Tools ------------------------------------------------------------------------------------------------------------

  readonly handlers: ToolHandlers = {
    cf_plan: async (input, scope) => {
      if (input.action === "create" || input.action === "remediate") throw new ConnectorError("unsupported_operation");
      const { project } = scope.context;
      const key = digest({ project, environment: input.env, ref: input.ref, action: input.action, desiredDigest: input.desiredDigest, baseDigest: input.baseDigest });
      const draft = this.#drafts.get(key);
      // The same answer for a wrong digest, another project and a draft that never existed.
      if (draft === undefined) throw new ConnectorError("plan_changed");
      const now = this.#host.clock();
      const position = (): number => draft.parts.findIndex((item) => item.ref === input.ref);
      const usable = position() >= 0 && now < this.#find(draft.parts[0]!.planDigest)!.plan.expiresAt && this.report(draft.parts[0]!.planDigest) === null;
      try {
        if (!usable) draft.parts = this.publish(compilePlan({ ...draft.request, createdAt: now, expiresAt: later(now, draft.seconds) }, this.#host.inventory), draft.extras);
      } catch (error) {
        if (!(error instanceof Refusal)) throw error;
        throw new ConnectorError(["stale_base", "target_missing", "already_absent", "already_exists", "nothing_to_change"].includes(error.code) ? "source_changed" : "unsupported_operation", { cause: error });
      }
      const entry = this.#find(draft.parts[position()]!.planDigest)!;
      const change = entry.plan.changes[entry.position]!;
      const diffRef = handle("diff", entry.planDigest);
      this.#host.store.putOnce(`artifacts/${diffRef.slice(4)}`, canonical(change.diff as unknown as Json));
      return {
        data: {
          planDigest: entry.planDigest, diffRef, risk: change.risk, requiredGrant: change.capability,
          // There is a plan for the way back only when a job failed. Until then this names the strategy.
          recoveryRef: null, expiry: entry.plan.expiresAt,
        },
      };
    },
    cf_validate: async (input, scope) => {
      const entry = this.#find(input.planDigest);
      if (entry === null || entry.document["project"] !== scope.context.project || entry.plan.environment !== input.env) throw new ConnectorError("plan_changed");
      const { valid, blockers, currentDigest, blastRadius } = this.#validate(entry);
      const names = Object.keys(this.#host.preflights(this.knownGood()));
      return {
        data: { valid, blockers: [...new Set(blockers.map((item) => item.code))], currentDigest, tests: ["identity", "ownership", "drift", "cost", "expiry", "newest_upload", ...names], blastRadius: [...blastRadius] },
        // It compares with the host's last snapshot. The call that carries the plan out reads the resource again.
        coverage: partial("compared_with_snapshot"),
      };
    },
    cf_apply: async (input, scope) => {
      const { entry, report, sent } = await this.#run(input, scope, (change) => !(change.kind === "worker" && ["deploy", "rollback"].includes(change.action)));
      this.#refuse(entry, report, sent);
      const state = this.#confirmed(entry, entry.planDigest) ? "succeeded" as const : "verifying" as const;
      return answer({ jobRef: entry.jobRef, state, beforeDigest: String(entry.document["base_state_digest"]) }, state === "verifying" ? [report.waiting ?? "not_confirmed"] : []);
    },
    cf_deploy: async (input, scope) => {
      const bundle = this.#find(input.planDigest)?.bundleDigest;
      if (bundle !== input.bundleDigest) throw new ConnectorError("plan_changed");
      const { entry, report, sent } = await this.#run(input, scope, (change) => change.action === "deploy");
      this.#refuse(entry, report, sent);
      const version = this.#uploaded(entry);
      if (version === null) throw new ConnectorError("in_progress");
      return answer({ jobRef: entry.jobRef, targetVersion: version, verificationRef: this.#evidenceRef(entry) }, this.#open(entry, report));
    },
    cf_rollback: async (input, scope) => {
      const found = this.#find(input.planDigest);
      if (found === null || (found.plan.changes[found.position]!.desired as JsonObject | null)?.["version"] !== input.versionRef) throw new ConnectorError("plan_changed");
      const { entry, report, sent } = await this.#run(input, scope, (change) => change.kind === "worker" && change.action === "rollback");
      // Nothing was sent then. An answer would read as if something had been done; `cf_validate` names the blockers.
      this.#refuse(entry, report, sent);
      // The code is the old one again. What the newer code did to the data stays.
      return answer({ jobRef: entry.jobRef, restoredVersion: input.versionRef, blockers: [] }, [...this.#open(entry, report), "data_not_restored"]);
    },
    cf_job: async (input, scope) => {
      const planDigest = this.#host.store.get(`handles/${input.jobRef.startsWith("ref_") ? input.jobRef.slice(4).replace(/[^0-9a-f]/g, "") : ""}`);
      const entry = planDigest === null ? null : this.#find(planDigest);
      // Another project's job is as unknown as one that never was.
      if (entry === null || entry.jobRef !== input.jobRef || entry.document["project"] !== scope.context.project || entry.plan.environment !== input.env) throw new ConnectorError("resource_not_assigned");
      if (input.action === "stop") {
        this.#stop(entry);
      }
      return { data: this.#status(entry) };
    },
  };

  #evidenceRef(entry: Entry): string | null {
    return this.#confirmed(entry, entry.planDigest) ? handle("evidence", entry.planDigest) : null;
  }
  /** What a finished call still leaves open. */
  #open(entry: Entry, report: Report): string[] {
    if (this.#confirmed(entry, entry.planDigest)) return [];
    const steps = stepsOf(entry.plan);
    const at = this.#receipts(entry).findLast((item) => item.to === "dispatched")!.step!;
    return [report.waiting === "health_awaited" ? "health_not_checked" : "step_not_confirmed", ...(steps[at + 1]?.change === entry.ref ? ["traffic_steps_left"] : [])];
  }
  #status(entry: Entry) {
    const report = readJob(entry.plan, this.#ports(entry, NOBODY));
    const receipts = this.#receipts(entry);
    const name = (step: Step): string => `change_${entry.plan.changes.findIndex((item) => item.ref === step.change)}_${labelOf(step)}`;
    const unresolved = new Set(report?.unresolved);
    const over = report !== null && ["failed", "halted", "recovering"].includes(report.state);
    const steps = stepsOf(entry.plan).map((step, index) => {
      const own = receipts.filter((item) => item.step === index && item.to === "dispatched").length > 0;
      const state = receipts.some((item) => item.facts["confirmedStep"] === index) ? "succeeded" as const
        : unresolved.has(`${step.change} ${labelOf(step)}`) ? "unknown" as const
        : !own ? (over ? "stopped" as const : "queued" as const)
        : over ? "failed" as const : "verifying" as const;
      return { name: name(step), state };
    });
    const state = report === null ? "queued" as const : STATES[report.state];
    return {
      state, steps, verificationRef: this.#evidenceRef(entry),
      unresolved: stepsOf(entry.plan).filter((step) => unresolved.has(`${step.change} ${labelOf(step)}`)).map(name),
    };
  }
}

const labelOf = (step: Step): string => (step.kind === "traffic" ? `traffic_${step.percent}` : step.kind);
const STATES = {
  planned: "queued", validated: "queued", awaiting_approval: "queued", authorized: "queued", dispatched: "running", verifying: "verifying", verified: "succeeded",
  failed: "failed", halted: "stopped", unknown_effect: "unknown", recovering: "failed",
} as const;
const partial = (...gaps: string[]): Coverage => ({ nextCursor: null, gaps, complete: false });
const answer = <T extends ToolName>(data: HandlerAnswer<T>["data"], gaps: string[]): HandlerAnswer<T> => (gaps.length === 0 ? { data } : { data, coverage: partial(...gaps) });

/** Stands in where the engine only looks at its receipts. It answers nothing and takes nothing. */
const none = (): never => {
  throw new Refusal("no_provider", "this step works on receipts only");
};
const NOBODY: Provider = { simulated: true, observe: none, named: none, versions: none, uploaded: none, madeByUs: none, health: none, send: none };
