// The whole connector in one process: Session A's `invoke`, Session B's policy and ledger, this session's tools and
// Session F's simulated provider. integration: mock
import { randomBytes } from "node:crypto";
import { approvalSubjectDigest, createConnector, createHostContext, OPERATIONS, TOOL_NAMES } from "../../index.ts";
import type { HostContext, Ports, ProviderRequest, Result, ToolName, TransportPort } from "../../index.ts";
import { Credentials } from "../../identity/credentials.ts";
import { References, resourceKey } from "../../identity/profile.ts";
import { SyntheticVault } from "../../identity/vault.ts";
import { digest } from "../../plans/core.ts";
import type { JsonObject } from "../../plans/core.ts";
import type { ChangePlan, ChangeRequest, Inventory, Observed } from "../../plans/plan.ts";
import { compilePlan, stateDigest } from "../../plans/plan.ts";
import { ConnectorAuthority } from "../../policy/connector.ts";
import { Keyring } from "../../policy/keyring.ts";
import { Ledger } from "../../policy/ledger.ts";
import { codeOf } from "../../policy/reasons.ts";
import { ceiling } from "../../policy/operations.ts";
import { World } from "../../release/certification/world.ts";
import { ReleaseBook, versionRef } from "../../release/connector.ts";
import type { Host, Part, Recorded } from "../../release/connector.ts";
import { MemoryStore } from "../../release/journal.ts";
import type { Store } from "../../release/journal.ts";
import { migrationPreflight } from "../../changes/state/migrations.ts";
import { removalPreflight, storagePreflight } from "../../changes/state/resources.ts";
import { edgePreflight } from "../../changes/protected/edge.ts";
import { CONNECTOR_LIMITS, ConnectorHost, connectorCatalogue } from "../../mcp/connector.ts";
import { BUILT_IN } from "../../transport/handlers.ts";
import { McpServer } from "../../mcp/server.ts";
import { releasePreflight } from "../../release/preflight.ts";
import { positionOf, RestoreGate } from "../../release/restore.ts";
import type { Sight, Situation } from "../../release/restore.ts";
import { Journal } from "../../release/journal.ts";
import { SimulatedProvider } from "../../simulator/provider.ts";
import type { Scenario } from "../../simulator/provider.ts";
import { SimulatedTransport, sessionClock } from "../../simulator/transport.ts";
import { ACCOUNT, fakeId, fakeUuid, ZONE } from "../../simulator/world.ts";
import { KEYS, profileOf, sign } from "../B/world.ts";
import type { Signer } from "../B/world.ts";
import { copy } from "./helpers.ts";

export const iso = (seconds: number): string => new Date(seconds * 1000).toISOString().replace(".000Z", "Z");
export const why = (result: Result): string => (result.status === "error" ? `${result.error.code}/${result.error.reason}` : result.status);
const id = (name: string): string => fakeId(`a:${name}`);

/** Each resource under its alias: where the rehearsal world, Session B and the simulator keep it. */
const PLACES = {
  "worker-a": { local: "ref-a", kind: "worker", id: "worker-a", in: "script_settings", zoned: false },
  "worker-b": { local: "ref-b", kind: "worker", id: "worker-b", in: "script_settings", zoned: false },
  "queue-a": { local: "ref-queue", kind: "queue", id: id("queue"), in: "queues", zoned: false },
  "kv-a": { local: "ref-kv", kind: "kv", id: id("kv"), in: "kv", zoned: false },
  "dns-www": { local: "ref-dns", kind: "dns_record", id: id("dns-www"), in: "dns", zoned: true },
  "route-a": { local: "ref-route", kind: "worker_route", id: id("route"), in: "routes", zoned: true },
} as const;
export type Alias = keyof typeof PLACES;
const ALIASES = Object.keys(PLACES) as Alias[];
const ENABLED = ["workers.versions.create", "workers.deployments.create", "workers.settings.edit", "queues.edit", "kv.namespaces.update", "dns.records.edit", "workers.routes.update"];

export interface Options {
  readonly faults?: Scenario["faults"];
  readonly store?: Store;
  /** The process ends right before this write to its store, or around this contact with the provider. Counted from 1. */
  readonly diesAt?: number;
  /** A second store, apart from the first. With it, the host watches for a store that was put back. */
  readonly witness?: Store;
}
export type Stack = ReturnType<typeof stack>;

export function stack({ faults = [], store: disk = new MemoryStore(), diesAt = 0, witness }: Options = {}) {
  const provider = new SimulatedProvider({ name: "release", seed: 1, faults });
  const { collections } = provider.world;
  const own = (collection: string, name: string) => collections.get(collection)!.find((r) => r.account === ACCOUNT.a && r.id === name)!;
  // The shared world has one Worker and leaves out some settings. This adds what the tools read.
  const settings = own("script_settings", "worker-a");
  settings.body = { ...settings.body, observability: { enabled: true } };
  const queue = own("queues", id("queue"));
  queue.body = { settings: { message_retention_period: 345_600, delivery_delay: 0 }, ...queue.body };
  for (const name of ["scripts", "script_settings"]) collections.get(name)!.push({ ...copy(own(name, "worker-a")), id: "worker-b" });
  // What the versions in use are bound to, by the names in the two configurations.
  const secret = { type: "secret_text", name: "SIGNING_SEED" };
  settings.body = { ...settings.body, bindings: [{ type: "d1", name: "DB", id: fakeUuid("a:db") }, { type: "queue", name: "JOBS", queue_name: "queue-a" }, secret] };
  const second = own("script_settings", "worker-b");
  second.body = { ...second.body, bindings: [{ type: "service", name: "API", service: "worker-a" }, secret] };
  for (const name of ["versions", "deployments"]) {
    collections.get(name)!.push(...collections.get(name)!.filter((r) => r.account === ACCOUNT.a).map((r) => JSON.parse(
      JSON.stringify({ ...r, parent: "worker-b" }).replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, (text) => fakeUuid(`b of ${text}`)))));
  }
  let moments = 0;
  let dead = false;
  /** After its end, a process neither writes nor sends nor hears anything. */
  const moment = (): void => {
    if (++moments === diesAt) dead = true;
    if (dead) throw new Error("this process has ended");
  };
  const alive = (): void => { if (dead) throw new Error("this process has ended"); };
  const store: Store = {
    putOnce: (key, value) => (moment(), disk.putOnce(key, value)),
    get: (key) => (alive(), disk.get(key)),
    list: (folder) => (alive(), disk.list(folder)),
  };
  const started = sessionClock();
  let ahead = 0;
  const clock = { ...started, now: () => started.now() + ahead * 1000 };
  const seconds = (): number => Math.floor(clock.now() / 1000);

  // Session B: the ledger, one signed profile, and a vault with one token for each role.
  const ledger = new Ledger(":memory:", new Keyring(KEYS), seconds);
  ledger.releaseHalt(sign("operator", { contract: "gefi.cloudflare.halt-release.v1", halt_seq: ledger.status().halt_seq }));
  const profile = profileOf("demo-gefi", "dev", (p: any) => {
    p.account.id = ACCOUNT.a;
    p.zones[0].id = ZONE.a;
    p.resources = ALIASES.map((alias) => ({ alias, label: alias, kind: PLACES[alias].kind, id: PLACES[alias].id, zone: PLACES[alias].zoned ? "zone-a" : null, access: "modify" }));
  });
  ledger.activateProfile(sign("issuer", profile));
  const vault = new SyntheticVault();
  for (const { role, handle } of profile.vault) {
    const permissions = [...ceiling(role, "dev")] as string[];
    const known = new Set(vault.canaries());
    vault.put({ handle, type: "account_token", project: profile.project, environment: "dev", role, account: ACCOUNT.a, zones: [ZONE.a], permissions, not_before: seconds() - 60, expires_at: seconds() + 86_400 } as never);
    provider.world.tokens.set(vault.canaries().find((value: string) => !known.has(value))!, { permissions: new Set(permissions), accounts: new Set([ACCOUNT.a]), zones: new Set([ZONE.a]), expiresAt: null, kind: "account", status: "active" } as never);
  }
  const references = new References(randomBytes(32));
  const credentials = new Credentials(vault, { verify: async () => ({ status: "active", expires_at: null }) } as never, { lowestUsable: (handle: string) => ledger.lowestUsable(handle) }, seconds);
  const authorityNow = () => new ConnectorAuthority({ ledger, references, credentials, clock: seconds, operations: OPERATIONS, approvalSubjectDigest });
  let authority = authorityNow();
  const refs = Object.fromEntries(references.all(profile).flatMap((r) => (r.type === "resource" ? [[r.resource.alias, r.ref]] : []))) as Record<Alias, string>;

  // The inventory: the rehearsal world with this stack's references and the state that the simulator has now.
  const world = new World();
  const place = { accountId: ACCOUNT.a };
  const versionsOf = (worker: string) => collections.get("versions")!.filter((r) => r.account === ACCOUNT.a && r.parent === worker);
  const first = new Set(collections.get("versions")!.map((r) => r.id));
  const serves = (worker: string): readonly { version_id: string; percentage: number }[] =>
    collections.get("deployments")!.filter((r) => r.account === ACCOUNT.a && r.parent === worker).at(-1)!.body["versions"] as never;
  const stateOf = (alias: Alias, before: JsonObject): JsonObject => {
    const spot = PLACES[alias];
    const body = own(spot.in, spot.id).body as any;
    switch (spot.kind) {
      case "worker": return {
        ...before, observability: body.observability.enabled, logpush: body.logpush,
        active: serves(alias).map((v) => ({ version: versionRef({ ...place, nativeId: alias }, v.version_id), percent: v.percentage })),
      };
      case "queue": return { name: body.queue_name, retentionSeconds: body.settings.message_retention_period, deliveryDelaySeconds: body.settings.delivery_delay };
      case "kv": return { name: body.title };
      case "dns_record": return { type: body.type, name: body.name, content: body.content, ttl: body.ttl, proxied: body.proxied };
      case "worker_route": return { pattern: body.pattern, worker: body.script };
    }
  };
  let frozen: Map<string, { seen: Observed }> | null = null;
  const theirs = (seen: Observed | null): Observed | null => {
    const alias = ALIASES.find((item) => seen !== null && PLACES[item].local === seen.ref);
    if (alias === undefined || seen === null) return seen;
    return frozen?.get(refs[alias])?.seen ?? { ...seen, ref: refs[alias], dependents: [], state: stateOf(alias, seen.state as JsonObject) };
  };
  const local = (ref: string): string => { const found = ALIASES.find((item) => refs[item] === ref); return found === undefined ? ref : PLACES[found].local; };
  const inventory: Inventory = {
    observe: (ref) => theirs(world.cloud.observe(local(ref))),
    named: (kind, name) => theirs(world.cloud.named(kind, name)),
    versions: (ref) => {
      const worker = ALIASES.find((item) => refs[item] === ref)!;
      const like = world.cloud.versions(local(ref))[0]!;
      const part = world.manifest.components.find((item) => item.worker === worker)!;
      const fresh = { bundleDigest: part.bundle_sha256, configDigest: part.config_sha256 };
      return versionsOf(worker).toReversed().map((r) => ({ ...like, ...(first.has(r.id) ? {} : fresh), version: versionRef({ ...place, nativeId: worker }, r.id) }));
    },
  };
  world.now = iso(seconds());

  // The host: it records signed approvals, so it knows which plans have one.
  const refusals: string[] = [];
  const recorded = new Map<string, Recorded & { readonly id: string }>();
  /** Every approval that was recorded, by its name. `recorded` has the newest one of each plan. */
  const all = new Map<string, Recorded & { readonly id: string; readonly planDigest: string }>();
  let busy = 0;
  const over = new Set<string>();
  const end = (): void => {
    for (const planDigest of over) {
      try {
        ledger.stopRelease({ principal: agent, task: "task-one" } as never, planDigest);
      } catch {
        // The ledger never heard of this release, so there is nothing to end.
      }
    }
    over.clear();
  };
  const host: Host = {
    store, ...(witness === undefined ? {} : { gate: new RestoreGate(witness, world.policy) }), clock: () => iso(seconds()), inventory, policy: world.policy, budget: world.budget,
    approvals: {
      find: (planDigest, approvalId = recorded.get(planDigest)?.approvalId ?? "") => {
        const found = all.get(approvalId);
        if (found === undefined || found.planDigest !== planDigest) return null;
        const { id: _, planDigest: __, ...rest } = found;
        return rest;
      },
      revoked: (approvalId) => {
        const found = all.get(approvalId);
        return found === undefined || ledger.withdrawn("approval", found.id);
      },
      epoch: () => ledger.status().epoch,
      halted: () => (ledger.status().halted ? "emergency_halt" : null),
    },
    site: { profileDigest: digest(profile), target: null, resourceKey: (ref) => {
      const found = profile.resources.find((r) => refs[r.alias as Alias] === ref);
      return found === undefined ? digest(["not in the profile", ref]) : resourceKey(profile, found);
    } },
    ended: (planDigest) => {
      over.add(planDigest);
      if (busy === 0) end();
    },
    preflights: (good) => ({
      release: releasePreflight({ verified: world.manifest, built: { configs: world.built, target: null }, journals: world.journals, knownGood: new Set(good.keys()) }),
      migration: migrationPreflight(world.journals), storage: storagePreflight, removal: removalPreflight, edge: edgePreflight,
    }),
  };
  let book = new ReleaseBook(host);

  const base = { region: null, dependsOn: [], estimate: { microusd: 1000, source: "synthetic-rates" }, restore: null, retention: null } as const;
  const wanted = (changes: readonly Partial<ChangeRequest>[]): ChangeRequest[] => changes.map((item) => ({ ...base, desired: null, ...item, baseDigest: item.baseDigest ?? stateDigest(inventory.observe(item.ref!)!) }) as ChangeRequest);
  const releaseOf = (traffic: readonly number[] = [100], edit: (changes: any[]) => void = () => undefined): ChangeRequest[] => {
    const changes: any[] = copy(world.releaseOf(traffic)).map((item: any) => ({ ...item, ref: refs[item.desired.worker as Alias], dependsOn: item.dependsOn === undefined ? [] : [refs["worker-a"]] }));
    edit(changes);
    return wanted(changes);
  };
  const request = (changes: readonly ChangeRequest[], dataRecoveryPlan: string | null = null) => ({
    project: "demo-gefi", environment: "dev", account: "acct-a", actor: "planner", manager: "connector:demo", source: { kind: "manual", digest: null },
    artifactDigest: changes.some((item) => item.action === "deploy") ? world.manifest.manifest_digest : null, costCeilingMicrousd: 500_000, dataRecoveryPlan, changes,
  }) as const;
  const compile = (changes: readonly ChangeRequest[], dataPlan: string | null = null): ChangePlan => compilePlan({ ...request(changes, dataPlan), createdAt: iso(seconds()), expiresAt: iso(seconds() + 7200) }, inventory);
  const extras = { built: world.built, identity: world.release };
  const publish = (changes: readonly ChangeRequest[] = releaseOf(), recovers: string | null = null, dataPlan: string | null = null): readonly Part[] => book.publish(compile(changes, dataPlan), { ...extras, recovers });
  const setting = (alias: Alias, desired: JsonObject, action = alias.startsWith("worker") ? "configure" : "update"): ChangeRequest[] =>
    wanted([{ ref: refs[alias], kind: { worker: "worker", queue: "queue", kv: "kv_namespace", dns_record: "dns_record", worker_route: "worker_route" }[PLACES[alias].kind], action, desired }]);

  const uploads: ProviderRequest[] = [];
  const calls: string[] = [];
  const through = new SimulatedTransport(provider);
  const wire: TransportPort = { integration: "mock", send: async (sent, signal) => {
    moment();
    calls.push(sent.operationId);
    if (sent.operationId === "workers.versions.create") uploads.push(sent);
    const response = await through.send(sent, signal);
    moment();
    return response;
  } };
  let agent = { kind: "agent", id: "demo-gefi-agent" };
  let task = "task-one";
  // A session of the policy lasts 15 minutes, so each call brings a new one, unless a test keeps one.
  let kept: HostContext | null = null;
  const context = (): HostContext => kept ?? createHostContext(authority.contextFor(agent as never, task, "session-one", "demo-gefi", "dev"));
  /** The ports of one process. They are silent once it has ended. */
  const living = <T extends object>(port: T): T => Object.fromEntries(Object.entries(port).map(([name, f]) => [name, (...args: unknown[]) => (alive(), f(...args))])) as T;
  const swapped = new Map<string, JsonObject>();
  const ports = (): Ports => ({
    ...Object.fromEntries(Object.entries(authority.ports).map(([name, port]) => [name, living(port)])) as unknown as typeof authority.ports,
    transport: authority.watch(wire), handlers: { ...book.handlers, cf_inspect: (input, scope) => (input.view === "deployments" ? authority.look : BUILT_IN.cf_inspect!)(input, scope) },
    plans: { get: async (at, planDigest) => swapped.get(planDigest) ?? book.plans.get(at, planDigest) },
  });

  const connector = createConnector({ clock, enabledOperations: ENABLED });
  let number = 0;
  const approve = (part: Part, seconds_ = 900, edit: object = {}, signer: Signer = "reviewer"): string => {
    const name = `approval-${++number}`;
    const plan = book.document(part.planDigest)!;
    const nonce = digest(name).slice(0, 32);
    const terms = { approvalId: name, reviewer: "reviewer-one", nonce, epoch: ledger.status().epoch, maxCostMicrousd: 1000, issuedAt: iso(seconds()), expiresAt: iso(seconds() + seconds_) };
    const body = {
      contract: "gefi.cloudflare.approval.v1", approval_id: name, nonce, principal: { kind: "agent", id: "demo-gefi-agent" }, task: "task-one", project: "demo-gefi", environment: "dev",
      profile_digest: plan["profile_digest"], operation: plan["operation"], resource_key: plan["resource_key"], expected_state_digest: plan["base_state_digest"], plan_digest: part.planDigest, artifact_digest: plan["artifact_digest"],
      max_cost_microusd: 1000, policy_epoch: ledger.status().epoch, issued_at: terms.issuedAt, expires_at: terms.expiresAt, ...edit,
    };
    try {
      const made = { ...terms, id: ledger.recordApproval(sign(signer, body as never)) };
      recorded.set(part.planDigest, made);
      all.set(name, { ...made, planDigest: part.planDigest });
    } catch (error) {
      refusals.push(codeOf(error));
    }
    return name;
  };
  const withdraw = (part: Part): void => {
    ledger.withdraw(sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node: "approval", identity: recorded.get(part.planDigest)!.id }));
  };
  const call = async (tool: ToolName, more: object): Promise<Result> => {
    busy++;
    try {
      return await connector.invoke(context(), { tool, input: { requestId: `00000000-0000-4000-8000-${String(++number).padStart(12, "0")}`, profile: "demo-gefi", env: "dev", version: 1, deadlineMs: 5000, ...more } }, ports());
    } finally {
      if (--busy === 0) end();
    }
  };
  /** The same connector behind Session A's and F's MCP server, as an agent sees it: JSON-RPC in, JSON-RPC out. */
  const client = async (): Promise<(method: string, params?: object) => Promise<any>> => {
    const answers = new Map<unknown, unknown>();
    const live = new Proxy({} as Ports, { get: (_, key) => ports()[key as keyof Ports], ownKeys: () => Reflect.ownKeys(ports()), getOwnPropertyDescriptor: (_, key) => ({ configurable: true, enumerable: true, value: ports()[key as keyof Ports] }) });
    // Session F's next version asks the host what to show. This one shows everything.
    const parts = { invoke: connector.invoke, context, ports: live, clock, offered: () => new Set(TOOL_NAMES) };
    const server = new McpServer(connectorCatalogue(), new ConnectorHost(parts), (message) => { answers.set(message["id"], message); }, CONNECTOR_LIMITS);
    let id = 0;
    const ask = async (method: string, params: object = {}): Promise<any> => {
      const mine = ++id;
      busy++;
      await server.receive({ jsonrpc: "2.0", id: mine, method, params });
      if (--busy === 0) end();
      return answers.get(mine);
    };
    await ask("initialize", { protocolVersion: "2025-11-25", capabilities: {}, clientInfo: { name: "test", version: "1" } });
    await server.receive({ jsonrpc: "2.0", method: "notifications/initialized" });
    return ask;
  };
  let observation: { readonly key: string; readonly at: string } | null = null;
  /** A saved scan is immutable. Elapsed wall time alone does not publish a new snapshot. */
  const situation = (edit: (sight: Sight) => Sight = (sight) => sight): Situation => {
    const records = [...ALIASES.map((alias) => refs[alias]), "ref-db"].map((ref) => {
      const seen = inventory.observe(ref)!;
      const active = ((seen.state as JsonObject)["active"] ?? []) as unknown as readonly { version: string }[];
      return {
        ref, kind: seen.kind, usable: true, state: stateDigest(seen), active: active.map((item) => item.version),
        versions: seen.kind === "worker" ? inventory.versions(ref).map((item) => item.version) : [],
        ...(seen.kind === "d1_database" ? { migration: positionOf(seen.state, world.journals[ref]) } : {}),
      };
    });
    const key = digest([ahead, records]);
    if (observation?.key !== key) observation = { key, at: iso(seconds()) };
    const { at } = observation;
    const sights = records.map((sight) => edit({ ...sight, observedAt: at, snapshot: key }));
    return {
      project: world.policy.project, environment: world.policy.environment, account: world.policy.account, journal: new Journal(store), sights, evidence: (version) => book.versionEvidence(version),
      trusted: new Set(book.knownGood().keys()), journals: world.journals, authority: { epoch: host.approvals.epoch, revoked: host.approvals.revoked }, approvals: ledger.journal.verify("demo-gefi"),
    };
  };
  /** Session B's ledger moves to its next epoch, as its own restore does. No approval from before counts after that. */
  const nextEpoch = (): void => {
    ledger.engageHalt();
    ledger.releaseHalt(sign("operator", { contract: "gefi.cloudflare.halt-release.v1", halt_seq: ledger.status().halt_seq }));
    ledger.activateProfile(sign("issuer", profile));
  };
  const reserved = new Map<string, string>();
  /** The host reserves a release of several Workers in the ledger, once every part has its approval. */
  const reserve = async (part: Part): Promise<void> => {
    const release = (planDigest: string) => book.document(planDigest)!["release"] as { digest: string; position: number; resource_keys: string[] };
    const mine = release(part.planDigest);
    const parts = [...recorded.keys()].filter((item) => release(item).digest === mine.digest).sort((x, y) => release(x).position - release(y).position);
    if (mine.resource_keys.length === 1 || parts.length < mine.resource_keys.length || reserved.has(mine.digest)) return;
    for (const item of parts) {
      const { ref, artifact_digest: artifact, version_ref: version } = book.document(item)! as Record<string, unknown>;
      await call("cf_inspect", { ref, ...(artifact !== null || version ? { view: "deployments", page: { limit: 20 } } : { view: "summary" }) });
    }
    try {
      authority.reserveRelease(context(), parts.map((item) => ({ plan: book.document(item), approvalRef: recorded.get(item)!.approvalId })));
      reserved.set(mine.digest, "reserved");
    } catch (error) {
      refusals.push(codeOf(error));
    }
  };
  const once = (part: Part, attempt: number) => ({ planDigest: part.planDigest, idempotencyKey: `key-${attempt}-${part.planDigest.slice(0, 32)}` });
  const deploy = (part: Part, approvalRef: string, attempt = 1, more: object = {}): Promise<Result> => reserve(part).then(() => call("cf_deploy", { ...once(part, attempt), bundleDigest: part.bundleDigest, approvalRef, ...more }));
  const apply = (part: Part, approvalRef: string, attempt = 1, more: object = {}): Promise<Result> => call("cf_apply", { ...once(part, attempt), approvalRef, ...more });
  const rollback = (part: Part, versionRef_: string, approvalRef: string, attempt = 1, more: object = {}): Promise<Result> => call("cf_rollback", { ...once(part, attempt), versionRef: versionRef_, approvalRef, ...more });
  const job = (jobRef: string, action: "status" | "stop" = "status"): Promise<Result> => call("cf_job", { jobRef, action });

  return {
    provider, collections, ledger, world, inventory, refs, host, context, uploads, calls, serves, own, stateOf, releaseOf, wanted, request, compile, extras, publish, setting,
    approve, withdraw, reserve, refusals, call, client, deploy, apply, rollback, job, recorded, place, profile, situation, nextEpoch,
    get book() { return book; },
    /** A new process: everything in memory is gone, the stored receipts and plans are not. */
    restart: (): void => {
      if (dead) reserved.clear();
      dead = false;
      over.clear();
      authority = authorityNow();
      book = new ReleaseBook(host);
    },
    /** Whether the process has ended, and how many moments there were to end it. */
    died: (): boolean => dead,
    moments: (): number => moments,
    /** Calls come from somebody else from now on. */
    become: (id: string, work = "task-one"): void => { agent = { kind: "agent", id }; task = work; },
    /** The host hands out another document under the digest of a plan. */
    swap: (planDigest: string, document: JsonObject): void => { swapped.set(planDigest, document); },
    pass: (more: number): void => { ahead += more; world.now = iso(seconds()); },
    /** From now on the inventory shows the world as it is at this moment. */
    freeze: (): void => { frozen = null; frozen = new Map(ALIASES.map((alias) => [refs[alias], { seen: inventory.observe(refs[alias])! }])); },
    /** The session that is open now stays in use, for instance when a halt comes. */
    keep: (): void => { kept = context(); },
    effects: (): string[] => provider.effects.map((item) => item.operation),
    old: (worker: "worker-a" | "worker-b"): string => versionRef({ ...place, nativeId: worker }, serves(worker)[0]!.version_id),
    healthy: (part: Part): Promise<string> => book.confirm(part.planDigest, { ok: true, release: world.release }),
  };
}
