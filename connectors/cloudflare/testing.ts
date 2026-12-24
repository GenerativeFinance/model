/**
 * Fixtures and in-memory ports for tests. Nothing here is durable or safe for real use, and every result made with these
 * parts says `integration: "mock"`.
 */
import { randomUUID } from "node:crypto";
import { approvalSubjectDigest, createHostContext, digest } from "./contracts/v1/index.ts";
import type {
  Allowed, AuditRecord, BudgetPort, Clock, CredentialPort, HostContext, HostContextInput, Json, JournalPort, PendingChange, PlanPort, PolicyPort, Ports,
  Privilege, ProviderRequest, ProviderResponse, RedactorPort, ReplayPort, ReplayState, ResourceBinding, TransportPort,
} from "./contracts/v1/index.ts";
import { OPERATIONS } from "./registry/registry.ts";

export const FIXED_TIME = "2026-01-01T00:00:00Z";
const START_MS = Date.parse(FIXED_TIME);

/** Made-up identifiers. Their shape is real, so that the leak checks have something to find. */
export const ACCOUNT_ID = "a".repeat(32);
export const FOREIGN_ACCOUNT_ID = "b".repeat(32);
export const ZONE_ID = "c".repeat(32);
export const QUEUE_ID = "d".repeat(32);
export const DATABASE_ID = "00000000-0000-4000-8000-0000000000d1";

const resource = (over: Partial<ResourceBinding> & Pick<ResourceBinding, "ref" | "kind" | "nativeId">): ResourceBinding => ({
  label: over.ref, revision: null, profile: "demo-dev", env: "dev", parentRef: "acct-a", accountId: ACCOUNT_ID, zoneId: null, ...over,
});
/** The common fixture of epic #48: `ref-a` is `worker-a`, bound to `queue-a`. */
export const RESOURCES: readonly ResourceBinding[] = [
  resource({ ref: "acct-a", kind: "account", nativeId: ACCOUNT_ID, parentRef: null }),
  resource({ ref: "zone-a", kind: "zone", nativeId: ZONE_ID, zoneId: ZONE_ID }),
  resource({ ref: "ref-a", kind: "worker", nativeId: "worker-a", label: "worker-a" }),
  resource({ ref: "queue-a", kind: "queue", nativeId: QUEUE_ID, otherIds: { name: "queue-a" } }),
  resource({ ref: "db-a", kind: "d1_database", nativeId: DATABASE_ID }),
  resource({ ref: "site-a", kind: "pages_project", nativeId: "site-a" }),
  resource({ ref: "bucket-a", kind: "r2_bucket", nativeId: "bucket-a" }),
];
export const contextInput = (over: Partial<HostContextInput> = {}): HostContextInput => ({
  principal: { kind: "agent", alias: "agent-a" }, project: "demo-gefi", assignments: [{ profile: "demo-dev", env: "dev" }],
  capabilities: ["R", "S", "P"], policyRevision: "policy-1", lease: { id: "lease-1", fencingToken: 1, expiresAtMs: START_MS + 3_600_000 },
  vaultBinding: "vault-demo", resources: RESOURCES, ...over,
});
export const demoContext = (over: Partial<HostContextInput> = {}): HostContext => createHostContext(contextInput(over));
/** A second project with a Worker of the same name in another account. */
export const foreignContext = (): HostContext =>
  demoContext({
    project: "demo-other", principal: { kind: "agent", alias: "agent-b" },
    resources: [
      resource({ ref: "acct-b", kind: "account", nativeId: FOREIGN_ACCOUNT_ID, accountId: FOREIGN_ACCOUNT_ID, parentRef: null }),
      resource({ ref: "ref-b", kind: "worker", nativeId: "worker-a", label: "worker-a", accountId: FOREIGN_ACCOUNT_ID, parentRef: "acct-b" }),
    ],
  });
export const common = (over: object = {}) => ({
  requestId: "00000000-0000-4000-8000-000000000001", profile: "demo-dev", env: "dev", version: 1, deadlineMs: 10_000, ...over,
});

/** Time moves only when something waits for it, or when a test says so. */
export class ManualClock implements Clock {
  #now = START_MS;
  #timers: { at: number; callback: () => void }[] = [];
  readonly waits: number[] = [];
  /** Waits up to this long pass by themselves. */
  autoMs: number;
  constructor(autoMs = 0) {
    this.autoMs = autoMs;
  }
  now = () => this.#now;
  random = () => 0.5;
  after = (ms: number, callback: () => void) => {
    const timer = { at: this.#now + ms, callback };
    this.#timers.push(timer);
    if (ms <= this.autoMs) {
      this.waits.push(ms);
      setImmediate(() => { if (this.#timers.includes(timer)) this.advance(Math.max(0, timer.at - this.#now)); });
    }
    return () => { this.#timers = this.#timers.filter((each) => each !== timer); };
  };
  advance(ms: number): void {
    this.#now += ms;
    const due = this.#timers.filter((timer) => timer.at <= this.#now).sort((a, b) => a.at - b.at);
    this.#timers = this.#timers.filter((timer) => timer.at > this.#now);
    due.forEach((timer) => timer.callback());
  }
}

export class MemoryJournal implements JournalPort {
  readonly records: AuditRecord[] = [];
  append = async (record: AuditRecord) => {
    this.records.push(structuredClone(record));
    return { auditId: `audit-${this.records.length}` };
  };
}

export interface PolicyOptions {
  /** Privileges for which the test policy pretends that a human approved exactly the requested change. */
  readonly approve?: Privilege;
  readonly operations?: readonly string[];
  readonly maxCostUnits?: number;
}
/** Allows what the context's capabilities allow. Real decisions come from session B. */
export class DemoPolicy implements PolicyPort {
  revoked = false;
  authorizations = 0;
  readonly #options: PolicyOptions;
  constructor(options: PolicyOptions = {}) {
    this.#options = options;
  }
  authorize: PolicyPort["authorize"] = async ({ context, operations, subject }) => {
    this.authorizations += 1;
    const { approve, maxCostUnits = 64 } = this.#options;
    const allowed = operations.filter((id) => this.#options.operations?.includes(id) ?? OPERATIONS.get(id)?.state !== "unavailable");
    const expiresAtMs = START_MS + 3_600_000;
    const terms = { nonce: "nonce-0123456789abcdef", expiresAtMs, maxCostUnits, privilege: approve ?? ("R" as const) };
    const approval: Allowed["approval"] = subject && approve
      ? { ref: String(subject.change["approvalRef"] ?? "approval-1"), approver: "human-a", ...terms, subjectDigest: approvalSubjectDigest(subject, allowed, terms) }
      : null;
    return {
      decision: "allow", policyRevision: context.policyRevision, authorizationRef: "authz-1", operations: allowed, expiresAtMs, maxCostUnits, approval,
    };
  };
  isCurrent = async () => !this.revoked;
  /** State digests that match the plan. Null accepts any. */
  expected: ReadonlySet<string> | null = null;
  readonly changes: PendingChange[] = [];
  beforeChange = async (_: HostContext, __: Allowed, change: PendingChange) => {
    this.changes.push(change);
    return this.expected === null || this.expected.has(change.observedDigest);
  };
}

export class MemoryBudget implements BudgetPort {
  left: number;
  readonly settled: number[] = [];
  constructor(left = 10_000) {
    this.left = left;
  }
  reserve = async (_: HostContext, max: number) => (this.left >= max ? { id: randomUUID() } : null);
  settle = async (_: { readonly id: string }, used: number) => {
    this.settled.push(used);
    this.left -= used;
  };
}

export class MemoryReplay implements ReplayPort {
  readonly entries = new Map<string, { digest: string; state: "running" | "unknown" | "done"; response: Json }>();
  claim = async (key: string, digest: string): Promise<ReplayState> => {
    const entry = this.entries.get(key);
    if (!entry) {
      this.entries.set(key, { digest, state: "running", response: null });
      return { state: "new" };
    }
    if (entry.digest !== digest) return { state: "conflict" };
    return entry.state === "done" ? { state: "done", response: entry.response } : { state: entry.state };
  };
  finish: ReplayPort["finish"] = async (key, outcome) => {
    const entry = this.entries.get(key);
    if (!entry) return;
    if (outcome.state === "released") this.entries.delete(key);
    else this.entries.set(key, { ...entry, state: outcome.state, response: outcome.state === "done" ? outcome.response : null });
  };
}

export const DEMO_PLAN: Json = { contract: "demo.plan", target: "ref-a", action: "deploy" };
/** Keeps plans by digest, as session D's store would. */
export class MemoryPlans implements PlanPort {
  readonly plans = new Map<string, Json>([[digest(DEMO_PLAN), DEMO_PLAN]]);
  get = async (_: HostContext, planDigest: string) => this.plans.get(planDigest) ?? null;
}

export const passRedactor: RedactorPort = { redact: async (data) => data };
export const demoCredentials: CredentialPort = { headersFor: async () => ({ authorization: "Bearer demo-placeholder" }) };

export const respond = (status: number, body: string | Uint8Array, headers: Readonly<Record<string, string>> = {}): ProviderResponse => ({
  status,
  headers: { "content-type": "application/json", ...headers },
  body: (async function* () { yield typeof body === "string" ? Buffer.from(body) : body; })(),
});
export const ok = (result: Json, info?: Json, headers?: Readonly<Record<string, string>>): ProviderResponse =>
  respond(200, JSON.stringify({ success: true, errors: [], messages: [], result, ...(info === undefined ? {} : { result_info: info }) }), headers);

type Reply = ProviderResponse | Error | "hang";
/** Answers from a list or a function and remembers every request. Opens no connection. */
export class MockTransport implements TransportPort {
  readonly integration = "mock" as const;
  readonly requests: ProviderRequest[] = [];
  readonly #reply: (request: ProviderRequest, index: number) => Reply;
  constructor(reply: readonly Reply[] | ((request: ProviderRequest, index: number) => Reply)) {
    this.#reply = typeof reply === "function" ? reply : (_, index) => reply[index] ?? new Error("no more prepared answers");
  }
  send = (request: ProviderRequest): Promise<ProviderResponse> => {
    this.requests.push(request);
    const reply = this.#reply(request, this.requests.length - 1);
    if (reply === "hang") return new Promise(() => {});
    return reply instanceof Error ? Promise.reject(reply) : Promise.resolve(reply);
  };
}

export const WORKER_SETTINGS: Json = {
  compatibility_date: "2025-12-01", usage_model: "standard", logpush: false,
  bindings: [{ type: "queue", name: "QUEUE", queue_name: "queue-a" }],
};
export function demoPorts(transport: TransportPort, over: Partial<Ports> = {}) {
  return {
    policy: new DemoPolicy(), journal: new MemoryJournal(), redactor: passRedactor, budget: new MemoryBudget(), replay: new MemoryReplay(), plans: new MemoryPlans(),
    credentials: demoCredentials, transport, ...over,
  } satisfies Ports;
}
