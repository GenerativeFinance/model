/**
 * The whole connector as one host would run it: MCP server (F) -> `invoke` (A) -> policy, ledger, credentials, redaction
 * and journal (B) -> handlers of Sessions A, C, D and E -> simulated provider (F). No handler and no policy is a stand-in.
 *
 * Two things are still synthetic. The provider is simulated. The inventory that plans compare with is read from the
 * simulated world by this file, because Session C's `planInventory` knows no versions and not Session D's state fields.
 * integration: mock
 */

import { randomBytes } from 'node:crypto';
import { edgePreflight } from '../../../changes/protected/edge.ts';
import { migrationPreflight } from '../../../changes/state/migrations.ts';
import { removalPreflight, storagePreflight } from '../../../changes/state/resources.ts';
import { Credentials } from '../../../identity/credentials.ts';
import { type Profile, References, resourceKey } from '../../../identity/profile.ts';
import { SyntheticVault } from '../../../identity/vault.ts';
import { approvalSubjectDigest, createConnector, createHostContext, OPERATIONS } from '../../../index.ts';
import type { Clock, HostContext, ToolHandlers, ToolName } from '../../../index.ts';
import { composePorts, reserveRelease, type Composed } from '../../../mcp/compose.ts';
import { CONNECTOR_LIMITS, connectorCatalogue, ConnectorHost } from '../../../mcp/connector.ts';
import { CaseStore } from '../../../mcp/cases.ts';
import { EvidenceStore, postureEvidence } from '../../../mcp/evidence.ts';
import { peerHandlers, simulatedScan } from '../../../mcp/handlers.ts';
import { offeredTools } from '../../../mcp/offer.ts';
import { McpServer, type JsonRecord, type LogEntry } from '../../../mcp/server.ts';
import { digest, type JsonObject } from '../../../plans/core.ts';
import { type ChangeRequest, compilePlan, type Inventory, type Observed, stateDigest } from '../../../plans/plan.ts';
import { ConnectorAuthority } from '../../../policy/connector.ts';
import { Keyring } from '../../../policy/keyring.ts';
import { Ledger } from '../../../policy/ledger.ts';
import { ceiling } from '../../../policy/operations.ts';
import type { Env } from '../../../policy/shape.ts';
import { World } from '../../../release/certification/world.ts';
import { type Host, type Part, type Recorded, ReleaseBook, versionRef } from '../../../release/connector.ts';
import { MemoryStore } from '../../../release/journal.ts';
import { releasePreflight } from '../../../release/preflight.ts';
import { SCENARIOS } from '../../../simulator/fixtures.ts';
import { SimulatedProvider, type Scenario } from '../../../simulator/provider.ts';
import { sessionClock, SimulatedTransport } from '../../../simulator/transport.ts';
import { ACCOUNT, fakeId, fakeUuid, type Resource, ZONE } from '../../../simulator/world.ts';
import { workerSourceHandler } from '../../../workers/read/index.ts';
import { ConnectorError } from '../../../contracts/v1/errors.ts';
import { KEYS, profileOf, sign } from '../../B/world.ts';

/** Every change that Session D's handlers can send. */
export const CHANGE_OPERATIONS = ['workers.versions.create', 'workers.deployments.create', 'workers.settings.edit', 'queues.edit', 'kv.namespaces.update', 'dns.records.edit', 'workers.routes.update'];
const id = (name: string): string => fakeId(`a:${name}`);
/** Alias: the rehearsal world's name, the profile's kind, the provider's identifier, and the simulator's collection. */
const PLACES = {
  'worker-a': ['ref-a', 'worker', 'worker-a', 'script_settings'], 'worker-b': ['ref-b', 'worker', 'worker-b', 'script_settings'],
  'queue-a': ['ref-queue', 'queue', id('queue'), 'queues'], 'kv-a': ['ref-kv', 'kv', id('kv'), 'kv'], 'd1-a': ['ref-db', 'd1', fakeUuid('a:db'), 'd1'],
  'dns-www': ['ref-dns', 'dns_record', id('dns-www'), 'dns'], 'route-a': ['ref-route', 'worker_route', id('route'), 'routes'],
} as const;
export type Alias = keyof typeof PLACES;
const ALIASES = Object.keys(PLACES) as Alias[];
const PLAN_KIND = { worker: 'worker', queue: 'queue', kv: 'kv_namespace', d1: 'd1_database', dns_record: 'dns_record', worker_route: 'worker_route' } as const;

export const iso = (seconds: number): string => new Date(seconds * 1000).toISOString().replace('.000Z', 'Z');
export const why = (r: any): string => (r.status === 'error' ? `${r.error.code}/${r.error.reason}` : r.status);
export type Changes = readonly Partial<ChangeRequest>[];
type Shared = { -readonly [K in keyof Profile]: any };

export interface Options {
  readonly scenario?: Scenario;
  readonly faults?: Scenario['faults'];
  readonly environment?: Env;
  readonly who?: 'agent' | 'auditor';
  readonly enabled?: readonly string[];
  readonly profile?: (profile: Shared) => void;
  /** Session E's registered health checks. */
  readonly checks?: ReadonlyMap<string, object>;
}
export type Stack = Awaited<ReturnType<typeof realStack>>;

export async function realStack({ scenario = SCENARIOS['healthy']!, faults, environment = 'dev', who = 'agent', enabled = CHANGE_OPERATIONS, profile: edit, checks }: Options = {}) {
  const provider = new SimulatedProvider({ ...scenario, ...(faults ? { faults } : {}) });
  const { collections } = provider.world;
  const rows = (name: string): Resource[] => collections.get(name)!;
  const own = (name: string, key: string): Resource => rows(name).find((r) => r.account === ACCOUNT.a && r.id === key)!;
  // The world has one Worker without the database that the synthetic build binds. This adds what the build needs.
  const first = own('script_settings', 'worker-a');
  first.body = { ...first.body, observability: { enabled: true }, bindings: [...(first.body['bindings'] as JsonObject[]), { type: 'd1', name: 'DB', database_id: fakeUuid('a:db') }] };
  rows('scripts').push({ ...structuredClone(own('scripts', 'worker-a')), id: 'worker-b', body: { ...structuredClone(own('scripts', 'worker-a').body), id: 'worker-b', tag: id('tag-b') } });
  rows('script_settings').push({ ...structuredClone(first), id: 'worker-b', body: { ...structuredClone(first.body), bindings: [{ type: 'service', name: 'API', service: 'worker-a' }] } });
  for (const name of ['versions', 'deployments']) {
    rows(name).push(...rows(name).filter((r) => r.account === ACCOUNT.a && r.parent === 'worker-a').map((r) => JSON.parse(
      JSON.stringify({ ...r, parent: 'worker-b' }).replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, (text) => fakeUuid(`b of ${text}`))) as Resource));
  }

  const started = sessionClock();
  let ahead = 0;
  const clock: Clock = { ...started, now: () => started.now() + ahead * 1000 };
  const seconds = (): number => Math.floor(clock.now() / 1000);

  // Session B: ledger, signed profile, and a vault with one token for each role.
  const ledger = new Ledger(':memory:', new Keyring(KEYS), seconds);
  const release = (): void => { ledger.releaseHalt(sign('operator', { contract: 'gefi.cloudflare.halt-release.v1', halt_seq: ledger.status().halt_seq })); };
  release();
  const profile = profileOf('demo-gefi', environment, (p: Shared) => {
    p.phase = 4;
    p.account.id = ACCOUNT.a;
    p.zones[0].id = ZONE.a;
    p.resources = ALIASES.map((alias) => ({ alias, label: alias, kind: PLACES[alias][1], id: PLACES[alias][2], zone: ['dns-www', 'route-a'].includes(alias) ? 'zone-a' : null, access: 'modify' }));
    edit?.(p);
  });
  const activate = (): void => { ledger.activateProfile(sign('issuer', profile)); };
  activate();
  const vault = new SyntheticVault();
  const tokens: string[] = [];
  for (const { role, handle } of profile.vault) {
    const permissions = [...ceiling(role, environment)] as string[];
    vault.put({ handle, type: 'account_token', project: profile.project, environment, role, account: ACCOUNT.a, zones: [ZONE.a], permissions, not_before: seconds() - 60, expires_at: seconds() + 86_400 });
    const raw = vault.canaries().find((value) => !tokens.includes(value))!;
    tokens.push(raw);
    provider.world.tokens.set(raw, { permissions: new Set(permissions), accounts: new Set([ACCOUNT.a]), zones: new Set([ZONE.a]), expiresAt: null, kind: 'account', status: 'active' });
  }
  const references = new References(randomBytes(32));
  const credentials = new Credentials(vault, { verify: async () => ({ status: 'active', expires_at: null }) }, { lowestUsable: (handle) => ledger.lowestUsable(handle) }, seconds);
  // A second project with the same labels in another account. The caller has no part in it.
  const other = profileOf('demo-two', environment, (p: Shared) => { p.account.id = ACCOUNT.b; p.zones[0].id = ZONE.b; });
  ledger.activateProfile(sign('issuer', other));
  const foreign = references.all(other).find((r) => r.type !== 'scope' && r.resource.kind === 'worker')!.ref;
  const refs = Object.fromEntries(references.all(profile).map((r) => [r.type === 'scope' ? r.alias : r.resource.alias, r.ref])) as Record<Alias | 'acct-a' | 'zone-a', string>;

  // What plans compare with: the rehearsal world's rules, with the references and the present state of this stack.
  const world = new World({ environment });
  world.now = iso(seconds());
  const place = { accountId: ACCOUNT.a };
  const versionsOf = (worker: string): Resource[] => rows('versions').filter((r) => r.account === ACCOUNT.a && r.parent === worker);
  const before = new Set(rows('versions').map((r) => r.id));
  const serves = (worker: string): readonly { version_id: string; percentage: number }[] =>
    rows('deployments').filter((r) => r.account === ACCOUNT.a && r.parent === worker).at(-1)!.body['versions'] as never;
  const stateOf = (alias: Alias, old: JsonObject): JsonObject => {
    const [, kind, key, collection] = PLACES[alias];
    const body = own(collection, key).body as any;
    switch (kind) {
      case 'worker': return {
        ...old, observability: body.observability.enabled, logpush: body.logpush,
        active: serves(alias).map((v) => ({ version: versionRef({ ...place, nativeId: alias }, v.version_id), percent: v.percentage })),
      };
      case 'queue': return { name: body.queue_name, retentionSeconds: body.settings.message_retention_period, deliveryDelaySeconds: body.settings.delivery_delay };
      case 'kv': return { name: body.title };
      case 'dns_record': return { type: body.type, name: body.name, content: body.content, ttl: body.ttl, proxied: body.proxied };
      case 'worker_route': return { pattern: body.pattern, worker: body.script };
      case 'd1': return old;
    }
  };
  const aliasOf = (ref: string): Alias | undefined => ALIASES.find((alias) => refs[alias] === ref);
  const seen = (found: Observed | null): Observed | null => {
    const alias = ALIASES.find((item) => PLACES[item][0] === found?.ref);
    return found === null || alias === undefined ? found : { ...found, ref: refs[alias], dependents: [], state: stateOf(alias, found.state as JsonObject) };
  };
  const inRehearsal = (ref: string): string => { const alias = aliasOf(ref); return alias === undefined ? ref : PLACES[alias][0]; };
  const inventory: Inventory = {
    observe: (ref) => seen(world.cloud.observe(inRehearsal(ref))),
    named: (kind, name) => seen(world.cloud.named(kind, name)),
    versions: (ref) => {
      const worker = aliasOf(ref)!;
      if (PLACES[worker]?.[1] !== 'worker') return []; // Only a Worker has uploads.
      const like = world.cloud.versions(inRehearsal(ref))[0]!;
      const part = world.manifest.components.find((item) => item.worker === worker)!;
      const databases = like.databases.map((item) => ({ ...item, ref: refs['d1-a'] }));
      return versionsOf(worker).toReversed().map((r) => ({ ...like, databases, ...(before.has(r.id) ? {} : { bundleDigest: part.bundle_sha256, configDigest: part.config_sha256 }), version: versionRef({ ...place, nativeId: worker }, r.id) }));
    },
  };
  const journals = { ...world.journals, [refs['d1-a']]: world.journals['ref-db']! };

  // The host: signed approvals that the ledger accepted, and Session D's book over them.
  type Signed = Recorded & { readonly digest: string; readonly planDigest: string };
  /** The newest approval of each plan, and every approval by its name. */
  const recorded = new Map<string, Signed>();
  const approvals = new Map<string, Signed>();
  // A release that is over is ended in the ledger as well, once the call that noticed it is back.
  const over = new Set<string>();
  let busy = 0;
  const end = (): void => {
    for (const planDigest of over) {
      try {
        ledger.stopRelease(caller as never, planDigest);
      } catch {
        // The ledger never heard of this release.
      }
    }
    over.clear();
  };
  const host: Host = {
    store: new MemoryStore(), clock: () => iso(seconds()), inventory, policy: world.policy, budget: world.budget,
    approvals: {
      find: (planDigest, approvalId) => {
        const found = approvalId === undefined ? recorded.get(planDigest) : approvals.get(approvalId);
        if (found?.planDigest !== planDigest) return null;
        const { digest: _, planDigest: __, ...rest } = found;
        return rest;
      },
      revoked: (approvalId) => { const found = approvals.get(approvalId); return found === undefined || ledger.withdrawn('approval', found.digest); },
      epoch: () => ledger.status().epoch,
      halted: () => (ledger.status().halted ? 'emergency_halt' : null),
    },
    site: { profileDigest: digest(profile), target: null, resourceKey: (ref) => {
      const found = profile.resources.find((r) => refs[r.alias as Alias] === ref);
      return found === undefined ? digest(['not in the profile', ref]) : resourceKey(profile, found);
    } },
    ended: (planDigest) => { over.add(planDigest); if (busy === 0) end(); },
    preflights: (good) => ({
      // Session D's next version compares the plan with what was built (pull request 149). The one in `main` ignores it.
      release: releasePreflight({ verified: world.manifest, ...{ built: { configs: world.built, target: null } }, journals, knownGood: new Set(good.keys()) }),
      migration: migrationPreflight(journals), storage: storagePreflight, removal: removalPreflight, edge: edgePreflight,
    }),
  };

  // Everything that a new process builds again. The ledger and the book's store stay.
  const assignment = { project: 'demo-gefi', profile: 'demo-gefi', env: environment, side: 'a' as const };
  const scanned = await simulatedScan(assignment, { ...scenario, faults: [] });
  const failure = (reason: ConstructorParameters<typeof ConnectorError>[0]): Error => new ConnectorError(reason);
  const cases = new CaseStore();
  const reviewed = new Map<string, { readonly modules: Readonly<Record<string, string>>; readonly commit: string | null }>();
  const reads: ToolHandlers = {
    ...(await peerHandlers(assignment, scenario, checks, cases)),
    ...(workerSourceHandler({ load: () => scanned, failure, maxAgeMs: 3_600_000, reviewed: (_worker, revision) => reviewed.get(revision) ?? null }) as unknown as ToolHandlers),
  };
  const connector = createConnector({ clock, enabledOperations: enabled });
  const evidence = new EvidenceStore();
  const caller = { principal: { kind: 'agent', id: `demo-gefi-${who}` }, task: 'task-one', session: 'session-one' } as const;
  let authority!: ConnectorAuthority;
  let book!: ReleaseBook;
  let ports!: Composed;
  let context: HostContext | null = null;
  let offered: ReadonlySet<ToolName> = new Set();
  const connect = (): void => {
    const input = authority.contextFor(caller.principal, caller.task, caller.session, 'demo-gefi', environment);
    context = createHostContext(input);
    const { rules } = ledger.permitted(caller, 'demo-gefi', environment);
    offered = offeredTools({ handlers: ports.handlers, admitted: authority.tools, rules, sensitive: who === 'auditor', enabledOperations: enabled });
  };
  const start = (): void => {
    authority = new ConnectorAuthority({ ledger, references, credentials, clock: seconds, operations: OPERATIONS, approvalSubjectDigest, posture: evidence });
    book = new ReleaseBook(host);
    ports = composePorts({ authority, book, transport: new SimulatedTransport(provider), reads });
    connect();
  };
  start();

  const sent: any[] = [];
  const log: LogEntry[] = [];
  const mcpHost = new ConnectorHost({
    invoke: connector.invoke, context: () => context, offered: () => offered, clock, log: (entry) => { log.push(entry); },
    // Read again for each call, so that a restart takes effect.
    get ports() { return ports; },
  });
  const server = new McpServer(connectorCatalogue(), mcpHost, (m) => sent.push(m), CONNECTOR_LIMITS);
  let own_ = 0;
  const ask = async (method: string, params: JsonRecord): Promise<any> => {
    const mine = (own_ += 1);
    await server.receive({ jsonrpc: '2.0', id: mine, method, params });
    const answer = sent.find((m) => m.id === mine);
    return answer.result ?? answer;
  };
  await ask('initialize', { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'test', version: '0' } });
  await server.receive({ jsonrpc: '2.0', method: 'notifications/initialized' });
  let n = 0;
  const during = async <T>(work: () => Promise<T>): Promise<T> => {
    busy += 1;
    try {
      return await work();
    } finally {
      busy -= 1;
      if (busy === 0) end();
    }
  };
  const call = async (name: string, input: object): Promise<any> => (await during(() => ask('tools/call', {
    name, arguments: { requestId: `00000000-0000-4000-8000-${String((n += 1)).padStart(12, '0')}`, profile: 'demo-gefi', env: environment, version: 1, deadlineMs: 5000, ...input },
  }))).structuredContent;

  // Plans, as the host's own planner would make them.
  const base = { region: null, dependsOn: [], estimate: { microusd: 1000, source: 'synthetic-rates' }, restore: null, retention: null } as const;
  const wanted = (changes: Changes): ChangeRequest[] =>
    changes.map((item) => ({ ...base, desired: null, ...item, baseDigest: item.baseDigest ?? stateDigest(inventory.observe(item.ref!)!) }) as ChangeRequest);
  const releaseOf = (traffic: readonly number[] = [100]): ChangeRequest[] => wanted(structuredClone(world.releaseOf(traffic)).map((item) => {
    const desired = item.desired as any;
    return { ...item, ref: refs[desired.worker as Alias], dependsOn: item.dependsOn === undefined ? [] : [refs['worker-a']], desired: { ...desired, databases: desired.databases.map((d: any) => ({ ...d, ref: refs['d1-a'] })) } };
  }));
  const setting = (alias: Alias, desired: JsonObject): ChangeRequest[] => wanted([{ ref: refs[alias], kind: PLAN_KIND[PLACES[alias][1]], action: PLACES[alias][1] === 'worker' ? 'configure' : 'update', desired }]);
  const rollbackOf = (worker: 'worker-a' | 'worker-b', version: string): ChangeRequest[] => wanted([{ ref: refs[worker], kind: 'worker', action: 'rollback', desired: { worker, version } }]);
  const request = (changes: readonly ChangeRequest[], dataRecoveryPlan: string | null = null) => ({
    project: 'demo-gefi', environment, account: 'acct-a', actor: 'planner', manager: 'connector:demo', source: { kind: 'manual', digest: null },
    artifactDigest: changes.some((item) => item.action === 'deploy') ? world.manifest.manifest_digest : null, costCeilingMicrousd: 500_000, dataRecoveryPlan, changes,
  }) as const;
  const extras = { built: world.built, identity: world.release };
  const publish = (changes: readonly ChangeRequest[], { recovers = null, dataPlan = null, seconds: lives = 7200 }: { recovers?: string | null; dataPlan?: string | null; seconds?: number } = {}): Part[] => {
    return [...book.publish(compilePlan({ ...request(changes, dataPlan), createdAt: iso(seconds()), expiresAt: iso(seconds() + lives) }, inventory), { ...extras, recovers })];
  };

  const approve = (part: Part, lives = 900, signer: 'reviewer' | 'stranger' = 'reviewer'): string => {
    const name = `approval-${(n += 1)}`;
    const plan = book.document(part.planDigest)!;
    const terms = { nonce: digest(name).slice(0, 32), epoch: ledger.status().epoch, issuedAt: iso(seconds()), expiresAt: iso(seconds() + lives) };
    const signed = ledger.recordApproval(sign(signer, {
      contract: 'gefi.cloudflare.approval.v1', approval_id: name, nonce: terms.nonce, principal: caller.principal, task: caller.task, project: 'demo-gefi', environment,
      profile_digest: plan['profile_digest'], operation: plan['operation'], resource_key: plan['resource_key'], expected_state_digest: plan['base_state_digest'], plan_digest: part.planDigest, artifact_digest: plan['artifact_digest'],
      max_cost_microusd: 1000, policy_epoch: terms.epoch, issued_at: terms.issuedAt, expires_at: terms.expiresAt,
    }));
    const entry: Signed = { ...terms, approvalId: name, reviewer: 'reviewer-one', maxCostMicrousd: 1000, digest: signed, planDigest: part.planDigest };
    recorded.set(part.planDigest, entry);
    approvals.set(name, entry);
    return name;
  };
  const refOf = (part: Part): string => recorded.get(part.planDigest)?.approvalId ?? 'approval-none';
  const once = (part: Part, attempt: number) => ({ planDigest: part.planDigest, approvalRef: refOf(part), idempotencyKey: `key-${attempt}-${part.planDigest.slice(0, 32)}` });

  /** Session C's stored scan as the evidence of Session B's check, and what the owner expects. Digests, as the tool takes them. */
  const assessable = (expected: object = {}, scan: any = scanned.snapshot) => {
    const made = postureEvidence({ scan, scope: scanned.scope, profile, references });
    return { ...made, snapshotDigest: evidence.put('snapshot', made.snapshot), ruleSetDigest: evidence.put('policy', {
      contract: 'gefi.cloudflare.posture-policy.v2', version: 1, owner: 'demo-owner', max_age_hours: 24, dns_only: [], hosts: ['www.zone-a.example', 'api.zone-a.example'], tls_min: '1.2',
      waf_phases: ['custom'], waf_hosts: ['www.zone-a.example'], access_hosts: [], public_paths: [], session_hours: 24, certificate_days: 14, api_operations: [], bindings: [{ worker: refs['worker-a'], names: ['JOBS', 'SIGNING_KEY'] }],
      public_buckets: [], residency: null, token_days: 90, advisories: [], exceptions: [], ...expected,
    }) };
  };

  return {
    references, evidence, cases, assessable, provider, ledger, vault, tokens, profile, refs, foreign, world, host, sent, log, server, mcpHost, inventory, reviewed, scanned, clock, seconds, serves, versionsOf, own, ask, call, wanted, releaseOf, setting, rollbackOf, request, extras, publish, approve, release,
    get authority() { return authority; }, get book() { return book; }, get ports() { return ports; }, get offered() { return offered; },
    invoke: connector.invoke,
    context: (): HostContext => context!,
    revoke: (): void => { context = null; server.grantChanged(); },
    /** After a halt was released, a person has to activate the profile again. */
    activate,
    /** A new session of the same caller. */
    reconnect: connect,
    restart: start,
    pass: (more: number): void => { ahead += more; world.now = iso(seconds()); },
    reserve: (parts: readonly Part[]) => reserveRelease({ authority, book, invoke: connector.invoke, ports: ports as never, context: context! }, parts.map((part) => ({ part, approvalRef: refOf(part) }))),
    /** The policy looks at one Worker itself. It settles what a lost answer left open. */
    look: (worker: Alias): Promise<any> => connector.invoke(context!, { tool: 'cf_inspect', input: {
      requestId: `00000000-0000-4000-9000-${String((n += 1)).padStart(12, '0')}`, profile: 'demo-gefi', env: environment, version: 1, deadlineMs: 5000, ref: refs[worker], view: 'deployments', page: { limit: 20 },
    } }, { ...ports, handlers: { cf_inspect: authority.look } } as never),
    deploy: (part: Part, attempt = 1, more: object = {}): Promise<any> => call('cf_deploy', { ...once(part, attempt), bundleDigest: part.bundleDigest, ...more }),
    apply: (part: Part, attempt = 1, more: object = {}): Promise<any> => call('cf_apply', { ...once(part, attempt), ...more }),
    rollback: (part: Part, version: string, attempt = 1, more: object = {}): Promise<any> => call('cf_rollback', { ...once(part, attempt), versionRef: version, ...more }),
    job: (part: Part, action: 'status' | 'stop' = 'status'): Promise<any> => call('cf_job', { jobRef: part.jobRef, action }),
    withdraw: (part: Part): void => { ledger.withdraw(sign('operator', { contract: 'gefi.cloudflare.withdrawal.v1', node: 'approval', identity: recorded.get(part.planDigest)!.digest })); },
    healthy: (part: Part): Promise<string> => book.confirm(part.planDigest, { ok: true, release: world.release }),
    version: (worker: 'worker-a' | 'worker-b'): string => versionRef({ ...place, nativeId: worker }, serves(worker)[0]!.version_id),
    shares: (worker: string): number[] => serves(worker).map((item) => item.percentage),
    effects: (): string[] => provider.effects.map((item) => item.operation),
    steps: (part: Part): string[] => ledger.stepsOf(part.planDigest).map((step) => step.state),
    events: () => ledger.journal.events('demo-gefi') as any[],
    /** The record that closes a call, in every chain. A call that names no project is in the chain of the host. */
    outcomes: () => ledger.journal.chains().flatMap((chain) => ledger.journal.events(chain)).filter((e) => e.event === 'connector_outcome') as any[],
    /** The policy's own reason for the last refusal. */
    denied: (): string | null => (ledger.journal.events('demo-gefi') as any[]).filter((e) => e.outcome === 'denied').at(-1)?.reason ?? null,
    close: (): void => { try { ledger.close(); } catch { /* A test closed it. */ } },
  };
}
