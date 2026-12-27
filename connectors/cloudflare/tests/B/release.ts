/**
 * Releases through Session A's real `invoke`: a simulated account with Workers, their versions and deployments, plans of
 * version 2, and a handler that carries out the next step. A test can replace any part of the handler with a worse one.
 * integration: mock
 */
import assert from "node:assert/strict";
import type { ConnectorConfig, HandlerScope, HostContext, Json, Ports, ProviderRequest, ResourceBinding, Result, ToolHandlers } from "../../index.ts";
import { disagreements } from "../../audit/review.ts";
import * as a from "../../index.ts";
import { ok as answer } from "../../testing.ts";
import type { Profile } from "../../identity/profile.ts";
import { resourceKey } from "../../identity/profile.ts";
import { digest } from "../../policy/canonical.ts";
import { ConnectorAuthority } from "../../policy/connector.ts";
import type { Approval, Step, StepPlan, Traffic } from "../../policy/documents.ts";
import { type Ledger } from "../../policy/ledger.ts";
import { type Env, stamp } from "../../policy/shape.ts";
import { bodyDigest, DEPLOYMENT, deploymentBody, entryOf, resourceDigest, SERVING, servingDigest, servingOf, UPLOAD, versionRef } from "../../policy/state.ts";
import { type Draft, hex, profileOf, sign, uuid, World } from "./world.ts";

export const CHANGE_OPERATIONS = [...a.OPERATIONS.values()].filter((o) => o.mutates).map((o) => o.id);
interface Served { readonly version_id: string; readonly percentage: number }

/** What the provider holds. Every call is kept, and so is every change that took effect. */
export class Cloud {
  readonly requests: ProviderRequest[] = [];
  readonly effects: { readonly operation: string; readonly url: string; readonly body: string }[] = [];
  readonly #deployments = new Map<string, { created_on: string; versions: Served[] }[]>();
  /** Something that happens instead of, or before, the normal answer. Return undefined to go on. */
  fault: ((r: ProviderRequest, apply: () => unknown) => unknown) | null = null;
  #n = 0;

  static key = (r: { url: string }): string => new URL(r.url).pathname.split("/").slice(4, 8).join("/");
  worker(account: string, script: string, versions: Served[] = [{ version_id: uuid(`v0 ${account} ${script}`), percentage: 100 }]): void {
    this.#push(`${account}/workers/scripts/${script}`, versions);
  }
  #push(key: string, versions: Served[]): void {
    this.#deployments.set(key, [{ created_on: new Date(1_700_000_000_000 + ++this.#n * 1000).toISOString(), versions }, ...(this.#deployments.get(key) ?? [])]);
  }
  serves(account: string, script: string): Served[] {
    return this.#deployments.get(`${account}/workers/scripts/${script}`)![0]!.versions;
  }

  send = async (r: ProviderRequest): Promise<a.ProviderResponse> => {
    this.requests.push(r);
    const key = Cloud.key(r);
    const text = r.body ? Buffer.from(r.body).toString("utf8") : "";
    const apply = (): Json => {
      if (r.operationId === SERVING) return { deployments: (this.#deployments.get(key) ?? []) as unknown as Json };
      if (r.method === "GET") return { id: new URL(r.url).pathname.split("/").at(-1)!, compatibility_date: "2025-12-01", bindings: [] };
      this.effects.push({ operation: r.operationId, url: r.url, body: text });
      if (r.operationId === UPLOAD) return { id: uuid(`uploaded ${++this.#n}`), number: this.#n };
      if (r.operationId === DEPLOYMENT) this.#push(key, (JSON.parse(text) as { versions: Served[] }).versions);
      return { id: uuid(`other ${++this.#n}`) };
    };
    const other = await this.fault?.(r, apply);
    if (other !== undefined) return other as a.ProviderResponse;
    return answer(apply());
  };
}

export interface Member {
  readonly plan: StepPlan;
  readonly approval: Approval;
}
let n = 0;
const next = (): string => String(++n).padStart(12, "0");
export const UPLOAD_BODY: Json = { metadata: { main_module: "index.js" }, files: [] };

/** Two Workers more than the common profile has, so that a release can have several parts. */
export const releaseProfile = (project = "demo-gefi", environment: Env = "dev", edit?: (p: Draft) => void): Profile =>
  profileOf(project, environment, (p) => {
    for (const name of ["worker-b", "worker-c"]) p.resources.push({ ...p.resources[0]!, alias: name, label: name, id: `w-${hex(`${project} ${environment} ${name}`, 12)}` });
    p.phase = 4;
    edit?.(p);
  });

export class Releases {
  readonly w: World;
  readonly cloud = new Cloud();
  authority!: ConnectorAuthority;
  ports!: Ports;
  readonly connector: ReturnType<typeof a.createConnector>;
  readonly environment: Env;
  /** What the handler does with the next step. Each is one hole that a wrong or hostile handler could try. */
  handler: (scope: HandlerScope, plan: StepPlan, target: ResourceBinding, steps: number) => Promise<void> = (scope, plan, target, steps) => this.run(scope, plan, target, steps);

  constructor(profiles = [releaseProfile(), releaseProfile("demo-two")], environment: Env = "dev", config: ConnectorConfig = {}) {
    this.w = new World(profiles);
    this.environment = environment;
    for (const p of profiles) for (const r of p.resources) if (r.kind === "worker") this.cloud.worker(p.account.id, r.id);
    this.build();
    const clock = { now: () => this.w.now * 1000, random: () => 0.5, after: (ms: number, f: () => void) => { const timer = setTimeout(f, ms); return () => clearTimeout(timer); } };
    this.connector = a.createConnector({ clock, enabledOperations: CHANGE_OPERATIONS, ...config });
  }
  /** Every test of a release ends with a comparison of its tables and its events. */
  close = (): void => {
    let found: string[] = [];
    try {
      this.w.ledger.status();
      found = disagreements(this.w.ledger);
    } catch {
      // The test closed the ledger itself.
    }
    this.w.close();
    assert.deepEqual(found, []);
  };
  /** Everything that a new process has: the file, and nothing from memory. */
  build(ledger?: Ledger): void {
    const { w } = this;
    if (ledger) w.adopt(ledger);
    this.authority = new ConnectorAuthority({ ledger: w.ledger, references: w.references, credentials: w.credentials, clock: w.clock, operations: a.OPERATIONS, approvalSubjectDigest: a.approvalSubjectDigest });
    const change = async (scope: HandlerScope): Promise<StepPlan> => {
      const plan = scope.plan as unknown as StepPlan;
      await this.handler(scope, plan, scope.context.resources.find((r) => r.ref === plan.ref)!, 1);
      return plan;
    };
    const job = (input: { planDigest: string }) => `ref_${digest(["job", input.planDigest]).slice(0, 40)}`;
    const handlers: ToolHandlers = {
      ...this.authority.handlers,
      cf_deploy: async (input, scope) => (await change(scope), { data: { jobRef: job(input), targetVersion: job(input), verificationRef: null } }),
      cf_rollback: async (input, scope) => (await change(scope), { data: { jobRef: job(input), restoredVersion: input.versionRef, blockers: [] } }),
      cf_apply: async (input, scope) => ({ data: { jobRef: job(input), state: "succeeded", beforeDigest: (await change(scope)).base_state_digest } }),
    };
    this.ports = { ...this.authority.ports, transport: this.authority.watch({ integration: "mock", send: this.cloud.send }), handlers, plans: { get: async (_c, d) => (w.plans.get(d) as Json | undefined) ?? null } };
  }

  /** What Session D's handler does: read what serves, do the next step, and read again. */
  async run(scope: HandlerScope, plan: StepPlan, target: ResourceBinding, steps: number, edit: (body: Json, operation: string) => Json = (b) => b): Promise<void> {
    const ids = new Map<string, string>();
    const look = async (): Promise<string> => {
      const { value } = await scope.gateway.read(SERVING, { target });
      const serving = servingOf(value, (id) => (ids.set(versionRef(target.accountId, target.nativeId, id), id), versionRef(target.accountId, target.nativeId, id)));
      return servingDigest(target.nativeId, serving!);
    };
    const rows = this.w.ledger.stepsOf(digest(plan));
    let at = rows.findIndex((s) => s.state !== "done");
    if (at < 0) return;
    let uploaded = this.uploads.get(digest(plan));
    if (plan.operation !== "deploy" && plan.operation !== "rollback") {
      const { operation } = plan.steps[0]!;
      const list = { kv: "kv.namespaces.list", worker_route: "workers.routes.list" }[plan.kind as "kv"];
      const single = { worker: "workers.settings.get", queue: "queues.get", dns_record: "dns.records.get" }[plan.kind as "worker"];
      const again = async (): Promise<Json> => (list ? ((await scope.gateway.list(list, { target }, { limit: 100 }, (item) => ({ key: String((item as { id: string }).id), value: item }))).items as Json) : (await scope.gateway.read(single, { target })).value);
      const value = await again();
      await scope.gateway.mutate(operation, { target, body: edit(this.setting, operation), observedDigest: resourceDigest(operation, entryOf(value, target.nativeId)) ?? digest("unclear") });
      await again();
      return;
    }
    const end = Math.min(plan.steps.length, at + steps + (plan.steps[at]!.operation === UPLOAD ? 1 : 0));
    for (; at < end; at++) {
      const step = plan.steps[at]!;
      const observedDigest = await look();
      if (step.operation === UPLOAD) {
        const { value } = await scope.gateway.mutate(UPLOAD, { target, observedDigest, body: edit(UPLOAD_BODY, UPLOAD) });
        this.uploads.set(digest(plan), (uploaded = (value as { id: string }).id));
        continue;
      }
      const body = deploymentBody(step.traffic!) as { versions: { version_id: string }[] };
      const real = { ...body, versions: body.versions.map((v) => ({ ...v, version_id: v.version_id.startsWith("$") ? uploaded! : (ids.get(v.version_id) ?? this.known.get(v.version_id) ?? "unknown") })) };
      await scope.gateway.mutate(DEPLOYMENT, { target, observedDigest, body: edit(real as unknown as Json, DEPLOYMENT) });
      await look();
    }
  }
  /** The body that the handler sends for a change of settings. */
  setting: Json = {};
  readonly uploads = new Map<string, string>();
  readonly known = new Map<string, string>();

  worker(alias = "worker-a", project = "demo-gefi") {
    const profile = this.w.profile(project, this.environment);
    const resource = profile.resources.find((r) => r.alias === alias)!;
    return { profile, resource, account: profile.account.id, ref: this.w.ref(alias, project, this.environment), key: resourceKey(profile, resource) };
  }
  serving(alias = "worker-a", project = "demo-gefi"): Traffic {
    const { account, resource } = this.worker(alias, project);
    return this.cloud.serves(account, resource.id).map((v) => {
      const version = versionRef(account, resource.id, v.version_id);
      this.known.set(version, v.version_id);
      return { version, percent: v.percentage };
    });
  }

  /** A plan for one Worker, before the parts of its release are known to each other. */
  draft(alias: string, project: string, kind: "deploy" | "rollback", shares: readonly number[], to: string | null = null): StepPlan {
    const { profile, resource, ref, key } = this.worker(alias, project);
    const base = this.serving(alias, project);
    const goal = kind === "deploy" ? "$step:0" : to!;
    const old = base.find((b) => b.version !== goal)?.version ?? goal;
    const state = (t: Traffic): string => servingDigest(resource.id, t);
    const moves = shares.map((percent): Traffic => (percent === 100 ? [{ version: goal, percent }] : [{ version: old, percent: 100 - percent }, { version: goal, percent }]));
    let before = state(base);
    const steps: Step[] = kind === "deploy" ? [{ operation: UPLOAD, state_digest: before, body_digest: bodyDigest(UPLOAD_BODY), traffic: null, max_cost_microusd: 400 }] : [];
    for (const traffic of moves) {
      steps.push({ operation: DEPLOYMENT, state_digest: before, body_digest: bodyDigest(deploymentBody(traffic)), traffic, max_cost_microusd: 100 });
      before = state(traffic);
    }
    return {
      contract: "gefi.cloudflare.plan.v2", project, environment: this.environment, profile_digest: digest(profile), operation: kind, kind: "worker", ref, resource_key: key,
      base_state_digest: state(base), desired_state_digest: before, artifact_digest: kind === "deploy" ? digest("artifact") : null, max_cost_microusd: 1000,
      created_at: stamp(this.w.now), expires_at: stamp(this.w.now + 7200), version_ref: kind === "rollback" ? to : null, recovers: null,
      release: { digest: digest(`release ${next()}`), position: 0, resource_keys: [key], depends_on: [] }, steps,
    }; // prettier-ignore
  }
  /** One release of all the drafts, in their order. Each part waits for the ones before it. */
  release(drafts: readonly StepPlan[], more: Partial<StepPlan> = {}): StepPlan[] {
    const id = digest(`release ${next()}`);
    return drafts.map((d, position) => this.stored({ ...d, ...more, release: { digest: id, position, resource_keys: drafts.map((x) => x.resource_key), depends_on: Array.from({ length: position }, (_, i) => i) } }));
  }
  stored(plan: StepPlan): StepPlan {
    this.w.plans.set(digest(plan), plan);
    return plan;
  }
  approve(plan: StepPlan, edit: Partial<Approval> = {}): Approval {
    return this.w.approve(plan as never, edit);
  }
  /** One Worker, approved. */
  single(shares: readonly number[] = [10, 50, 100], alias = "worker-a", project = "demo-gefi"): Member {
    const [plan] = this.release([this.draft(alias, project, "deploy", shares)]);
    return { plan: plan!, approval: this.approve(plan!) };
  }

  context(project = "demo-gefi", who = "agent", task = "task-one"): HostContext {
    return a.createHostContext(this.authority.contextFor({ kind: "agent", id: `${project}-${who}` }, task, "session-one", project, this.environment));
  }
  common(project = "demo-gefi") {
    return { requestId: `00000000-0000-4000-8000-${next()}`, profile: project, env: this.environment, version: 1, deadlineMs: 5_000 };
  }
  call(tool: string, input: object, context = this.context(), ports = this.ports): Promise<Result> {
    return this.connector.invoke(context, { tool, input: { ...this.common(context.project), ...input } }, ports);
  }
  input({ plan, approval }: { plan: StepPlan; approval: { approval_id: string } }, more: object = {}): object {
    const base = { planDigest: digest(plan), approvalRef: approval.approval_id, idempotencyKey: `key-${next()}${next()}` };
    return { ...base, ...(plan.operation === "deploy" ? { bundleDigest: plan.artifact_digest } : plan.operation === "rollback" ? { versionRef: plan.version_ref } : {}), ...more };
  }
  /** Carry out the next step of a member. */
  step(m: { plan: StepPlan; approval: { approval_id: string } }, more: object = {}, context = this.context(m.plan.project)): Promise<Result> {
    return this.call(m.plan.operation === "deploy" ? "cf_deploy" : m.plan.operation === "rollback" ? "cf_rollback" : "cf_apply", this.input(m, more), context);
  }
  /** The policy looks at a Worker through an ordinary read. */
  see(alias: string, project = "demo-gefi", context = this.context(project)): Promise<Result> {
    return this.call("cf_inspect", { ref: this.w.ref(alias, project, this.environment), view: "deployments", page: { limit: 20 } }, context, { ...this.ports, handlers: { cf_inspect: this.authority.look } });
  }
  states(m: { plan: StepPlan }): string[] {
    return this.w.ledger.stepsOf(digest(m.plan)).map((s) => s.state);
  }
  operator(contract: string, body: object): void {
    const e = sign("operator", { contract, ...body });
    if (contract.includes("closure")) this.w.ledger.closeRelease(e);
    else this.w.ledger.resolve(e);
  }
  close_release(m: { plan: StepPlan }): void {
    this.operator("gefi.cloudflare.release-closure.v1", { project: m.plan.project, environment: m.plan.environment, release_digest: m.plan.release.digest });
  }
}
export const why = (r: Result): string => (r.status === "error" ? r.error.reason : r.status);
/** The policy's own reason for the last refusal, from the audit chain. */
export const reason = (w: World, project = "demo-gefi"): string | null => w.events(project).filter((e) => e.outcome === "denied").at(-1)?.reason ?? null;
