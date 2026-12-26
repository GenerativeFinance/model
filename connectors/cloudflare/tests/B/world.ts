/**
 * A synthetic world: nine projects, fake keys made at run time, a fake vault and a fake provider that counts calls.
 * Nothing here names a real account, project, person or token. integration: mock
 */
import { createHash, createHmac, randomBytes } from "node:crypto";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Credentials, type TokenStatus } from "../../identity/credentials.ts";
import { parseProfile, type Profile, References, resourceKey } from "../../identity/profile.ts";
import { SyntheticVault } from "../../identity/vault.ts";
import { digest } from "../../policy/canonical.ts";
import { Cursors } from "../../policy/cursor.ts";
import type { Approval, Plan, SimplePlan } from "../../policy/documents.ts";
import { type Context, Gate, type Provider, type ProviderCall, type ProviderReply, type Result } from "../../policy/gate.ts";
import { type Envelope, type Key, Keyring, signedBytes } from "../../policy/keyring.ts";
import { Ledger, type Node } from "../../policy/ledger.ts";
import { ceiling, type CredentialRole, type Kind, KINDS, type Operation, OPERATIONS, RULES } from "../../policy/operations.ts";
import { type Env, seconds, stamp } from "../../policy/shape.ts";

export const NOW = seconds("2026-01-01T00:00:00Z");
export const hex = (text: string, n = 32): string => createHash("sha256").update(`synthetic:${text}`).digest("hex").slice(0, n);
export const uuid = (text: string): string => hex(text).replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, "$1-$2-$3-$4-$5");

/** Demo projects. The first two are those of model#48: same Worker label, different resource. */
export const PROJECTS = ["demo-gefi", "demo-two", "demo-three", "demo-four", "demo-five", "demo-six", "demo-seven", "demo-eight", "demo-nine"] as const;
const SHARED_ACCOUNT = hex("shared account");
const SHARED_ZONE = hex("shared zone");

type Mutable<T> = { -readonly [K in keyof T]: T[K] extends object ? Mutable<T[K]> : T[K] };
export type Draft = Mutable<Profile>;

/** Six projects share one account and one zone. Every project uses the same labels and aliases. */
export function profileOf(project: string, environment: Env = "dev", edit?: (p: Draft) => void): Profile {
  const n = PROJECTS.indexOf(project as (typeof PROJECTS)[number]);
  const own = (what: string): string => `${project}/${environment}/${what}`;
  const shared = n < 6;
  const zone = shared ? SHARED_ZONE : hex(own("zone"));
  const resource = (alias: string, kind: Kind, id: string, zoned = false, access: "read" | "modify" = "modify") => ({ alias, label: `Shop ${kind}`, kind, id, zone: zoned ? "zone-a" : null, access });
  const kinds = KINDS.filter((k) => k !== "account");
  const p: Draft = {
    contract: "gefi.cloudflare.project-profile.v1",
    project,
    environment,
    version: 1,
    phase: environment === "dev" ? 4 : 1,
    not_before: stamp(NOW - 3600),
    expires_at: stamp(NOW + 30 * 86_400),
    residency: "eu",
    account: { alias: "acct-a", id: shared ? SHARED_ACCOUNT : hex(own("account")) },
    zones: [{ alias: "zone-a", id: zone }],
    resources: [
      resource("worker-a", "worker", `w-${hex(own("worker"), 12)}`),
      resource("queue-a", "queue", hex(own("queue"))),
      resource("d1-a", "d1", uuid(own("d1"))),
      resource("r2-a", "r2", `b-${hex(own("r2"), 12)}`),
      resource("kv-a", "kv", hex(own("kv"))),
      resource("dns-a", "dns_record", hex(own("dns")), true),
      resource("route-a", "worker_route", hex(own("route")), true),
      resource("app-a", "access_app", uuid(own("app"))),
      resource("frozen-a", "worker", `f-${hex(own("frozen"), 12)}`, false, "read"),
    ],
    principals: [
      { id: `${project}-agent`, kind: "agent", operations: [...OPERATIONS], sensitive: false },
      { id: `${project}-auditor`, kind: "agent", operations: ["list", "inspect", "inspect_schema", "inspect_keys", "read_source"], sensitive: true },
    ],
    reviewers: ["reviewer-one"],
    operations: OPERATIONS.map((operation) => ({ operation, kinds: [...kinds] })),
    vault: (environment === "dev" ? (["reader", "dev_writer", "sensitive_writer", "destructive"] as const) : (["reader", "sensitive_writer"] as const)).map((role) => ({ role, handle: `vault://${project}/${environment}/${role.replace("_", "-")}` })),
    budget: { calls_per_day: 1_000_000, cost_microusd_per_day: 1_000_000_000, cost_microusd_per_operation: 5_000 },
    retention: { evidence_days: 30, audit_days: 365 },
  };
  edit?.(p);
  return p as Profile;
}

/** Fake authority keys, new in every process. */
const SECRETS: Record<string, Buffer> = Object.fromEntries(["issuer", "reviewer", "reviewer-two", "operator", "stranger"].map((k) => [k, randomBytes(32)]));
export const KEYS: Record<string, Key> = {
  "issuer-key": { actor: "issuer-one", kind: "human", role: "issuer", alg: "hmac-sha256", secret: SECRETS.issuer! },
  "reviewer-key": { actor: "reviewer-one", kind: "human", role: "reviewer", alg: "hmac-sha256", secret: SECRETS.reviewer! },
  "reviewer-two-key": { actor: "reviewer-two", kind: "human", role: "reviewer", alg: "hmac-sha256", secret: SECRETS["reviewer-two"]! },
  "operator-key": { actor: "operator-one", kind: "human", role: "operator", alg: "hmac-sha256", secret: SECRETS.operator! },
};
export type Signer = "issuer" | "reviewer" | "reviewer-two" | "operator" | "stranger";
export function sign(signer: Signer, body: unknown, keyId = `${signer}-key`): Envelope {
  return { body: body as Envelope["body"], key_id: keyId, mac: createHmac("sha256", SECRETS[signer]!).update(signedBytes(keyId, body)).digest("hex") };
}

/** Counts every contact, and refuses to be reached with a secret that does not belong to the call's project. */
export class FakeProvider implements Provider {
  readonly calls: ProviderCall[] = [];
  readonly observations: ProviderCall[] = [];
  readonly state = new Map<string, string>();
  reply: (call: ProviderCall, control: Parameters<Provider["execute"]>[2], raw: string) => ProviderReply | Promise<ProviderReply> = () => ok({ state: "active" });
  onObserve: (() => void | Promise<void>) | null = null;

  async observe(call: ProviderCall): Promise<string> {
    this.observations.push(call);
    await this.onObserve?.();
    return this.state.get(call.id ?? "") ?? BASE;
  }
  async execute(call: ProviderCall, secret: Parameters<Provider["execute"]>[1], control: Parameters<Provider["execute"]>[2]): Promise<ProviderReply> {
    this.calls.push(call);
    const reply = await this.reply(call, control, secret.use((raw) => raw));
    if (reply.outcome === "ok" && call.desired_state_digest !== null) this.state.set(call.id!, call.desired_state_digest);
    return reply;
  }
  /** Contacts of any kind. */
  get touched(): number {
    return this.calls.length + this.observations.length;
  }
}
export const ok = (body: unknown, next: string | null = null): ProviderReply => ({ outcome: "ok", status: 200, body, next, cost_microusd: 0 });
export const BASE = digest("state before");
export const WANTED = digest("state after");

let counter = 0;
export const requestId = (): string => uuid(`request ${++counter}`).replace(/^(.{14}).(.{4}).(.*)$/, "$1" + "4$2a$3");

export class World {
  readonly dir = mkdtempSync(join(tmpdir(), "cf-b-"));
  now = NOW;
  readonly clock = (): number => this.now;
  readonly keyring = new Keyring(KEYS);
  readonly vault = new SyntheticVault();
  readonly provider = new FakeProvider();
  readonly plans = new Map<string, unknown>();
  readonly references = new References(randomBytes(32));
  readonly cursors = new Cursors(randomBytes(32));
  readonly profiles = new Map<string, Profile>();
  ledger: Ledger;
  credentials: Credentials;
  gate: Gate;
  token: TokenStatus = { status: "active", expires_at: null };
  verifications = 0;

  constructor(profiles: readonly Profile[] = PROJECTS.map((p) => profileOf(p)), file = "authority.sqlite") {
    this.ledger = new Ledger(join(this.dir, file), this.keyring, this.clock);
    [this.credentials, this.gate] = this.#build();
    this.release();
    for (const p of profiles) this.activate(p);
  }
  #build(): [Credentials, Gate] {
    const verifier = { verify: (): Promise<TokenStatus> => (this.verifications++, Promise.resolve(this.token)) };
    const credentials = new Credentials(this.vault, verifier, { lowestUsable: (h) => this.ledger.lowestUsable(h) }, this.clock);
    const plans = { get: (d: string) => Promise.resolve(this.plans.get(d) ?? null) };
    return [credentials, new Gate({ ledger: this.ledger, references: this.references, credentials, cursors: this.cursors, provider: this.provider, plans, clock: this.clock })];
  }
  /** Use another ledger file, as after a restart or a restore. */
  adopt(ledger: Ledger): void {
    this.ledger = ledger;
    [this.credentials, this.gate] = this.#build();
  }
  close(): void {
    try {
      this.ledger.close();
    } catch {
      // A test may have closed it.
    }
    rmSync(this.dir, { recursive: true, force: true });
  }

  release(): void {
    this.ledger.releaseHalt(sign("operator", { contract: "gefi.cloudflare.halt-release.v1", halt_seq: this.ledger.status().halt_seq }));
  }
  activate(profile: Profile): void {
    this.ledger.activateProfile(sign("issuer", profile));
    this.profiles.set(`${profile.project}/${profile.environment}`, parseProfile(profile));
    for (const { role, handle } of profile.vault) this.#credential(profile, role, handle);
  }
  #credential(profile: Profile, role: CredentialRole, handle: string): void {
    this.vault.put({
      handle, type: "account_token", project: profile.project, environment: profile.environment, role, account: profile.account.id,
      zones: profile.zones.map((z) => z.id), permissions: [...ceiling(role, profile.environment)], not_before: NOW - 3600, expires_at: NOW + 60 * 86_400,
    }); // prettier-ignore
  }
  withdraw(node: Node, identity: string): void {
    this.ledger.withdraw(sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node, identity }));
  }

  profile(project = "demo-gefi", environment: Env = "dev"): Profile {
    return this.profiles.get(`${project}/${environment}`)!;
  }
  ref(alias: string, project = "demo-gefi", environment: Env = "dev"): string {
    const p = this.profile(project, environment);
    return this.references.all(p).find((t) => (t.type === "scope" ? t.alias : t.resource.alias) === alias)!.ref;
  }
  context(project = "demo-gefi", who = "agent", task = "task-one", session = "session-one"): Context {
    return this.gate.session({ kind: "agent", id: `${project}-${who}` }, task, session);
  }

  read(edit: Record<string, unknown> = {}, project = "demo-gefi"): Record<string, unknown> {
    return {
      contract: "gefi.cloudflare.request.v1", request_id: requestId(), profile: project, environment: "dev", operation: "inspect", kind: "worker",
      ref: this.ref("worker-a", project), deadline_ms: 5000, limit: 20, cursor: null, ...edit,
    }; // prettier-ignore
  }

  plan(edit: Partial<SimplePlan> = {}, alias = "worker-a", project = "demo-gefi", environment: Env = "dev"): SimplePlan {
    const p = this.profile(project, environment);
    const target = p.resources.find((r) => r.alias === alias)!;
    const plan: SimplePlan = {
      contract: "gefi.cloudflare.plan.v1", project, environment, profile_digest: digest(p), operation: "deploy", kind: target.kind,
      ref: this.ref(alias, project, environment), resource_key: resourceKey(p, target), base_state_digest: BASE, desired_state_digest: WANTED,
      artifact_digest: digest("artifact"), max_cost_microusd: 1000, created_at: stamp(this.now), expires_at: stamp(this.now + 3600), ...edit,
    }; // prettier-ignore
    this.plans.set(digest(plan), plan);
    return plan;
  }
  approval(plan: Plan, edit: Partial<Approval> = {}): Approval {
    const id = ++counter;
    return {
      contract: "gefi.cloudflare.approval.v1", approval_id: `approval-${id}`, nonce: hex(`nonce ${id} ${this.dir}`), principal: { kind: "agent", id: `${plan.project}-agent` },
      task: "task-one", project: plan.project, environment: plan.environment, profile_digest: plan.profile_digest, operation: plan.operation,
      resource_key: plan.resource_key, expected_state_digest: plan.base_state_digest, plan_digest: digest(plan), artifact_digest: plan.artifact_digest,
      max_cost_microusd: 1000, policy_epoch: this.ledger.status().epoch, issued_at: stamp(this.now), expires_at: stamp(this.now + 900), ...edit,
    }; // prettier-ignore
  }
  approve(plan: Plan, edit: Partial<Approval> = {}): Approval {
    const approval = this.approval(plan, edit);
    this.ledger.recordApproval(sign("reviewer", approval));
    return approval;
  }
  change(plan: Plan, approval: Approval | null, edit: Record<string, unknown> = {}): Record<string, unknown> {
    return {
      contract: "gefi.cloudflare.request.v1", request_id: requestId(), profile: plan.project, environment: plan.environment, operation: plan.operation,
      kind: plan.kind, ref: plan.ref, deadline_ms: 5000, plan_digest: digest(plan), approval_id: approval?.approval_id ?? null, idempotency_key: hex(`key ${++counter} ${this.dir}`), ...edit,
    }; // prettier-ignore
  }
  send(request: unknown, context = this.context()): Promise<Result> {
    return this.gate.invoke(context, typeof request === "string" ? request : JSON.stringify(request));
  }
  events(chain = "demo-gefi") {
    return this.ledger.journal.events(chain);
  }
}

export { type Operation, RULES };
