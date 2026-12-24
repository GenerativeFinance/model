// Records job traces from GeFi's real job coordinator, output store and spend cap, on a local throwaway PostgreSQL.
//
//   tsx capture.mts <GeFi platform/ folder> <postgres URL of an empty *_test database> <output folder> [<seed> <count>]
//
// Synthetic jobs, bytes and prices only. The object store, the supervisor, the queue and the clock are stand-ins. With a
// seed and a count it records random command sequences instead of the named scenarios. See README.md.
import { createHash } from "node:crypto";
import { mkdirSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [platform, url, out, seed, amount] = process.argv.slice(2);
if (!platform || !url || !out) throw new Error("usage: capture.mts PLATFORM DATABASE_URL OUTPUT [SEED COUNT]");
if (!new URL(url).pathname.endsWith("_test") || new URL(url).hostname !== "127.0.0.1") throw new Error("a local *_test database is required");
const load = (path: string) => import(pathToFileURL(resolve(platform, path)).href);
const need = createRequire(resolve(platform, "packages/db/package.json"));
const { drizzle } = need("drizzle-orm/postgres-js"), { migrate } = need("drizzle-orm/postgres-js/migrator"), postgres = need("postgres");
const { createDurableJobs } = await load("apps/api/src/durable-jobs.ts");
const { createOutputStore } = await load("apps/api/src/output-store.ts");
const { createSpendCap } = await load("apps/api/src/spend-cap.ts");
const { resolveProjectGrants: resolveGrants } = await load("apps/api/src/project-admission.ts");
const { createRunManifestRepository } = await load("apps/api/src/run-manifests.ts");
const { buildManifest } = await load("packages/schemas/src/domain/manifests.ts");
const { digest } = await load("packages/schemas/src/domain/common.ts");
const { JobSpec } = await load("packages/schemas/src/domain/jobs.ts");
const { postgresRepository } = await load("packages/db/src/repository.ts");

// The two pull request heads that were merged locally for this: output publication (1924) and spend cap (1933).
const REVISIONS = ["c1f688c92afb773a2938e4a209fbaf901cd28a58", "f2695d2bd6d93cf0920e29171a2b81dd291ae764"];
const BASE = Date.parse("2026-12-23T12:00:00Z"), MINUTE = 60_000, REGION = "eu";
const uuid = (n: number) => `15200000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const ORG = uuid(1), scope = { tenantId: ORG, projectId: "jobs" };
const people: Record<string, { organizationId: string; subject: string }> = {};
for (const [n, name] of ["worker-1", "worker-2", "owner"].entries()) people[name] = { organizationId: ORG, subject: `github|1520001${n}` };
const ceilings = { cpuSeconds: 120, memoryBytes: 1000, wallSeconds: 3600, artifactBytes: 1024, gpuCount: 0, spendingMicros: "15000000" };
const rate = (micros: string) => ({ micros, perUnits: 1, evidenceDigest: "e".repeat(64) });
const card = { schemaVersion: "gefi.compute-quote.v1", id: "synthetic-card", revision: 1, basis: "synthetic", region: REGION, currency: "USD", minorDigits: 2,
  validFrom: "2020-01-01T00:00:00Z", expiresAt: "2100-01-01T00:00:00Z",
  rates: { compute: rate("100000"), storage: rate("0"), transfer: rate("0"), coordination: rate("500000"), data_rights: rate("1000000"), fee: rate("500000") } };
const expected = { compute: "100", storage: "0", transfer: "0", coordination: "1", data_rights: "1", fee: "1" };

const sql = postgres(url, { max: 2, onnotice: () => undefined });
await migrate(drizzle(sql), { migrationsFolder: resolve(platform, "packages/db/drizzle") });
await sql`insert into organizations(id, name, slug) values (${ORG}, 'Jobs', 'jobs')`;
await sql`insert into domain_projects(organization_id, id) values (${ORG}, 'jobs')`;
for (const [n, who] of Object.values(people).entries()) {
  await sql`insert into users(id, email, display_name, identity_subject) values (${uuid(11 + n)}, ${`${n}@example.test`}, 'Synthetic', ${who.subject})`;
  await sql`insert into memberships(organization_id, user_id, role) values (${ORG}, ${uuid(11 + n)}, 'owner')`;
  await sql`insert into domain_project_grants(organization_id, project_id, user_id, permissions) values (${ORG}, 'jobs', ${uuid(11 + n)}, ${["jobs:write", "jobs:work", "jobs:recover", "runs:read", "runs:write"]})`;
}
const repo = postgresRepository(url);
const runs = createRunManifestRepository(repo, people["worker-1"], { resolveGrants, checkBindings: () => true, readPermittedArtifact: async () => { throw new Error("unused"); } });
const engine = { id: "engine", mediaType: "application/json", bytes: 1, sha256: "e".repeat(64) };
const { manifestId } = await runs.admit(await buildManifest({ schemaVersion: "gefi.domain.v1", scope, modelDefinitionId: "synthetic", modelVersionId: "v1", sourceRevision: "a".repeat(40),
  sourceDigest: "b".repeat(64), environmentDigest: "c".repeat(64), engine, datasets: [], transforms: [], numericalSemanticsId: "exact", parameters: {}, policies: ["d".repeat(64)], ceilings, requestedAssurance: "none" }));

const AUTHORITY: Record<string, string> = { message_sent: "queue", worker_stopped: "supervisor", object_created: "object_store", object_read: "object_store", cost_invoiced: "provider", region_approved: "placement_owner" };
type Fields = Record<string, unknown>;

/** One job, and everything that each system recorded about it. */
class Run {
  clock = 0; events: Fields[] = []; messages: string[] = []; quotes = 0; maxAttempts = 2;
  uploadFault: (() => Promise<void> | void) | null = null;
  private counts: Record<string, number> = {}; private used: string[] = []; private context: Fields = {}; private stops: { id: string; attempt: string; fence: number }[] = [];
  private bucket = new Map<string, Uint8Array>();
  constructor(readonly name: string) {}

  note(action: string, fields: Fields = {}, outcome = "accepted") {
    const source = AUTHORITY[action] ?? "job_database", sequence = this.counts[source] ?? 0, id = `${source}-${sequence}`;
    this.counts[source] = sequence + 1;
    this.events.push({ event_id: id, source, sequence, at: this.clock, action, outcome, ...fields });
    return id;
  }
  private now = () => BASE + this.clock;
  private jobs(who: string) {
    const spend = this.spend("worker-1");
    return createDurableJobs(repo, people[who], { resolveGrants, capacity: { cpuSlots: 10_000, memoryBytes: 1_000_000_000, gpuCount: 0 }, approveRun: spend.approveRun, exposureReceiptIds: () => [], now: this.now,
      executionStopped: (_state: unknown, _spec: unknown, attemptId: string, held: { fence: number }) => {
        const stop = this.stops.find(stop => stop.attempt === attemptId && stop.fence === held.fence);
        if (stop) this.used = [stop.id];
        return stop !== undefined;
      } });
  }
  private spend(who: string) {
    return createSpendCap(repo, people[who], { resolveGrants, isBudgetOwner: (_s: unknown, p: { userId: string }) => p.userId === uuid(13), budgetMinor: () => "1000000000", rateCard: () => card, quoteValidMs: 10 * MINUTE, now: this.now });
  }
  private store(who: string) {
    const seen = (action: string) => { this.used.push(this.note(action, this.context)); };
    const objects = {
      create: async (key: string, bytes: Uint8Array) => {
        const fault = this.uploadFault; this.uploadFault = null;
        if (fault && fault.name === "lost") { this.note("object_created", { ...this.context, region: REGION }, "unavailable"); throw new Error("storage_unavailable"); }
        const created = !this.bucket.has(key);
        if (created) this.bucket.set(key, bytes);
        this.note("object_created", { ...this.context, region: REGION }, created ? "accepted" : "already_exists");
        if (fault) { const { context } = this; await fault(); this.context = context; }
        return created;
      },
      read: async (key: string) => { const found = this.bucket.get(key) ?? null; if (found) seen("object_read"); return found; },
      list: async () => [], remove: async () => undefined,
    };
    return createOutputStore(repo, people[who], { resolveGrants, checkBindings: () => true, approveArtifactRead: () => true, objects, held: () => false, graceMs: MINUTE, now: this.now });
  }
  /** Runs one command and records its answer, whatever it is. */
  private async call(action: string, fields: Fields, work: () => Promise<Fields | void>) {
    this.used = [];
    let outcome = "accepted", extra: Fields = {};
    try { extra = (await work()) ?? {}; } catch (error) {
      outcome = error instanceof Error ? error.message : "";
      if (!/^[a-z][a-z_]+$/.test(outcome)) throw error;
    }
    const { status, ...rest } = extra;
    if (status) outcome = String(status);
    this.note(action, { ...fields, ...rest, relies_on: [...new Set(this.used)] }, outcome);
    return outcome;
  }
  private async issued() {
    const pending: string[] = await this.jobs("worker-1").pendingDispatches(scope);
    const [message] = pending.filter(item => !known.has(item));
    if (!message) return {};
    known.add(message); this.messages.push(message);
    return { issued: message };
  }

  spec(change: Fields = {}) {
    return { schemaVersion: "gefi.domain.v1", id: this.name, idempotencyKey: this.name, scope, runId: `${this.name}-run`, manifestId, ceilings, inputBytes: 1, maxInputBytes: 1, cpuSlots: 1, maxAttempts: this.maxAttempts, leaseSeconds: 60, ...change };
  }
  attempt = (n: number) => `${this.name}-a${n}`;
  async open() {
    this.note("region_approved", { region: REGION, reference: "synthetic-placement" });
    for (let n = 1; n <= this.maxAttempts; n++) await runs.attempt({ id: this.attempt(n), runId: `${this.name}-run`, manifestId, parentAttemptId: n > 1 ? this.attempt(n - 1) : null, createdAt: new Date(BASE).toISOString() });
  }
  async approve() {
    const { quoteDigest, quote } = await this.spend("worker-1").quote(this.spec(), "backtest", expected);
    return this.call("approve_cap", { amount: 1500, currency: "USD", expires_at: Date.parse(quote.expiresAt) - BASE }, () => this.spend("owner").approve(scope, this.name, quoteDigest, { amountMinor: "1500", currency: "USD" }));
  }
  async admit(change: Fields = {}) {
    const spec = this.spec(change);
    return this.call("admit", { digest: await digest("job-spec", JobSpec.parse(spec)) }, async () => { await this.jobs("worker-1").admit(spec); return this.issued(); });
  }
  send(message = this.messages.at(-1)!) { this.note("message_sent", { message }); }
  claim(worker = "worker-1", message = this.messages.at(-1)!) {
    return this.call("claim", { worker, message }, async () => {
      const { status, job } = await this.jobs(worker).deliver(message);
      if (status !== "claimed") return { status };
      return { attempt: this.attempt(job.attempt), parent: job.attempt > 1 ? this.attempt(job.attempt - 1) : null, fence: job.fence, lease_until: Date.parse(job.leaseUntil) - BASE };
    });
  }
  redrive(message = this.messages.at(-1)!) { return this.call("redrive", { message }, async () => { await this.jobs("worker-1").redrive(scope, message); return this.issued(); }); }
  heartbeat(fence: number, worker = "worker-1") { return this.call("heartbeat", { fence, worker }, async () => { await this.jobs(worker).heartbeat(scope, this.name, fence); }); }
  advance(stage: string, fence: number, worker = "worker-1", receipt?: string) {
    return this.call("advance", { stage, fence, worker, ...(receipt ? { receipt } : {}) }, async () => { await this.jobs(worker).advance(scope, this.name, fence, stage, receipt); });
  }
  measure(usage: { cpu_millis?: number; memory_bytes?: number; artifact_bytes?: number; cost_micros?: number }, fence: number, worker = "worker-1") {
    const { cpu_millis: cpu = null, memory_bytes: memory = null, artifact_bytes: artifact = null, cost_micros: cost = null } = usage;
    return this.call("measure", { fence, worker, usage: { cpu_millis: cpu, memory_bytes: memory, artifact_bytes: artifact, cost_micros: cost } }, async () => {
      await this.jobs(worker).measure(scope, this.name, fence, { cpuSeconds: cpu === null ? null : cpu / 1000, peakMemoryBytes: memory, artifactBytes: artifact, costMicros: cost === null ? null : String(cost) });
    });
  }
  cancel() { return this.call("cancel", {}, async () => { await this.jobs("worker-1").cancel(scope, this.name); }); }
  acknowledge(fence: number, worker = "worker-1") { return this.call("acknowledge_cancel", { fence, worker }, async () => { await this.jobs(worker).acknowledgeCancel(scope, this.name, fence); }); }
  recover() {
    return this.call("recover", {}, async () => { const job = await this.jobs("worker-1").recover(scope, this.name); return { fence: job.fence, ...(job.stage === "queued" ? await this.issued() : {}) }; });
  }
  stop(n: number, fence: number) { this.stops.push({ id: this.note("worker_stopped", { attempt: this.attempt(n), fence }), attempt: this.attempt(n), fence }); }
  async publish(n: number, fence: number, worker = "worker-1", value = `result ${n}`, receipt = `${this.name}-r${n}`) {
    const bytes = Buffer.from(JSON.stringify({ value })), sha256 = createHash("sha256").update(bytes).digest("hex");
    this.context = { attempt: this.attempt(n), digest: sha256 };
    return this.call("publish", { ...this.context, receipt, fence, worker }, async () => {
      await this.store(worker).publish({ id: receipt, scope, runId: `${this.name}-run`, attemptId: this.attempt(n), manifestId, modelVersionId: "v1", createdAt: new Date(BASE).toISOString(),
        artifact: { id: `${this.name}-output`, mediaType: "application/json", bytes: bytes.length, sha256 } }, fence, bytes);
    });
  }
  download(n: number) {
    const sha256 = createHash("sha256").update(JSON.stringify({ value: `result ${n}` })).digest("hex"), receipt = `${this.name}-r${n}`;
    this.context = { attempt: this.attempt(n), digest: sha256 };
    return this.call("download", { receipt }, async () => { await this.store("owner").download(scope, receipt); });
  }
  invoice(n: number, reference: string, value: number, amends: string | null = null) { this.note("cost_invoiced", { attempt: this.attempt(n), reference, amount: value, currency: "USD", amends }); }
  cost(n: number, reference: string, value: number, amends: string | null = null, currency = "USD") {
    return this.call("record_cost", { attempt: this.attempt(n), reference, amount: value, currency, amends }, async () => {
      await this.spend("worker-1").recordCost(scope, this.name, { reference, attemptId: this.attempt(n), currency, amountMinor: String(value), amends });
    });
  }
  settle() { return this.call("settle", {}, async () => ({ amount: Number((await this.spend("worker-1").settle(scope, this.name)).costMinor), currency: "USD" })); }

  async start() { await this.open(); await this.approve(); await this.admit(); this.send(); }
  /** From a claimed attempt to an accepted, readable result. */
  async finish(n: number, fence: number, worker = "worker-1") {
    await this.advance("evaluating", fence, worker);
    await this.publish(n, fence, worker);
    await this.advance("publishing", fence, worker);
    this.stop(n, fence);
    await this.advance("completed", fence, worker, `${this.name}-r${n}`);
  }
  async pay(n: number, value: number) { this.invoice(n, `invoice-${n}`, value); await this.cost(n, `invoice-${n}`, value); }
  async write() {
    const trace = { contract: "gefi.model.job-trace.v1", trace_id: this.name, origin: "captured", source_revisions: REVISIONS, job: { job_id: this.name, spec_digest: await digest("job-spec", JobSpec.parse(this.spec())), max_attempts: this.maxAttempts,
      wall_ms: ceilings.wallSeconds * 1000, lease_ms: MINUTE, dispatch_deadline_ms: 15 * MINUTE, ceilings: { cpu_millis: ceilings.cpuSeconds * 1000, memory_bytes: ceilings.memoryBytes, artifact_bytes: ceilings.artifactBytes, cost_micros: Number(ceilings.spendingMicros) } },
      events: this.events };
    const lines = this.events.map(event => `  ${JSON.stringify(event)}`).join(",\n"); // One event on each line.
    writeFileSync(join(out!, `${this.name}.json`), `${JSON.stringify({ ...trace, events: [] }, null, 1).replace(/"events": \[\]/, `"events": [\n${lines}\n ]`)}\n`);
  }
}
const known = new Set<string>();

const scenarios: Record<string, (run: Run) => Promise<void>> = {
  async clean(run) {
    await run.start(); await run.claim();
    await run.advance("training", 1); await run.measure({ cpu_millis: 1500, cost_micros: 100 }, 1);
    await run.finish(1, 1); await run.pay(1, 940); await run.settle(); await run.download(1);
  },
  async "repeated-delivery"(run) {
    await run.start(); await run.admit(); run.send();
    await run.claim(); await run.claim("worker-2"); await run.claim();
    await run.advance("evaluating", 1); await run.publish(1, 1); await run.publish(1, 1); await run.advance("publishing", 1); run.stop(1, 1);
    await run.advance("completed", 1, "worker-1", `${run.name}-r1`); await run.publish(1, 1); await run.claim("worker-2");
    await run.pay(1, 700); await run.cost(1, "invoice-1", 700); await run.settle(); await run.settle(); await run.download(1); await run.admit();
  },
  async "lease-loss"(run) {
    await run.start(); await run.claim(); await run.advance("training", 1);
    run.clock += 30_000; await run.heartbeat(1); await run.recover();
    run.clock += MINUTE; await run.recover(); run.stop(1, 1); await run.recover(); run.send();
    await run.claim("worker-2"); await run.advance("evaluating", 1); await run.publish(1, 1); await run.heartbeat(1);
    await run.finish(2, 3, "worker-2"); await run.pay(2, 500); await run.settle(); await run.pay(1, 200); await run.settle(); await run.download(2); await run.download(1);
  },
  async "stale-finalization"(run) {
    await run.start(); await run.claim(); await run.advance("evaluating", 1);
    run.uploadFault = async () => { run.clock += MINUTE; run.stop(1, 1); await run.recover(); run.send(); await run.claim("worker-2"); };
    await run.publish(1, 1); await run.advance("publishing", 1); await run.advance("completed", 1, "worker-1", `${run.name}-r1`);
    await run.finish(2, 3, "worker-2"); await run.pay(1, 300); await run.pay(2, 400); await run.settle(); await run.download(2);
  },
  async "failed-upload"(run) {
    await run.start(); await run.claim(); await run.advance("evaluating", 1);
    run.uploadFault = async function lost() { /* The object store answers with an error. */ };
    await run.publish(1, 1); await run.advance("publishing", 1); await run.advance("completed", 1, "worker-1", `${run.name}-r1`);
    await run.publish(1, 1); run.stop(1, 1); await run.advance("completed", 1, "worker-1", `${run.name}-r1`); await run.pay(1, 600); await run.settle(); await run.download(1);
  },
  async "cancel-queued"(run) { await run.start(); await run.cancel(); await run.cancel(); await run.claim(); await run.settle(); },
  async "cancel-running"(run) {
    await run.start(); await run.claim(); await run.advance("evaluating", 1); await run.publish(1, 1); await run.acknowledge(1); await run.cancel(); await run.heartbeat(1);
    await run.advance("publishing", 1); await run.acknowledge(1); run.stop(1, 1); await run.acknowledge(1); await run.settle(); await run.pay(1, 120); await run.settle(); await run.download(1); await run.recover();
  },
  async "late-cost"(run) {
    await run.start(); await run.claim(); await run.finish(1, 1); await run.settle(); await run.pay(1, 900); await run.settle();
    run.invoice(1, "invoice-late", 80); await run.cost(1, "invoice-late", 80); await run.cost(1, "invoice-late", 80);
    run.invoice(1, "credit-1", -50, "invoice-1"); await run.cost(1, "credit-1", -50, "invoice-1"); await run.settle(); await run.download(1);
  },
  async "expired-dispatch"(run) {
    await run.start(); const first = run.messages[0]!; await run.redrive(); run.clock += 15 * MINUTE; await run.claim(); await run.redrive();
    await run.approve(); await run.redrive(); run.send(); await run.claim("worker-1", first); await run.claim(); await run.finish(1, 1); await run.pay(1, 610); await run.settle(); await run.download(1);
  },
  async "over-budget"(run) {
    await run.start(); await run.claim(); await run.advance("training", 1); await run.measure({ cpu_millis: 90_000 }, 1); await run.measure({ cpu_millis: 80_000 }, 1); await run.measure({ cpu_millis: 90_000, cost_micros: 5 }, 1);
    await run.measure({ cost_micros: 4 }, 1); await run.measure({ cpu_millis: 120_001 }, 1); await run.advance("evaluating", 1); await run.pay(1, 1700); await run.settle();
    run.clock += MINUTE; await run.recover(); run.stop(1, 1); await run.recover(); await run.settle();
  },
  async "attempts-used-up"(run) {
    await run.start(); await run.claim(); run.clock += MINUTE; run.stop(1, 1); await run.recover(); run.send(); await run.claim("worker-2"); run.clock += MINUTE; run.stop(2, 3); await run.recover();
    await run.claim(); await run.pay(1, 10); await run.pay(2, 20); await run.settle();
  },
  async "wall-limit"(run) {
    await run.start(); await run.claim(); run.clock += 59 * MINUTE; run.stop(1, 1); await run.recover(); run.clock += MINUTE; await run.claim(); await run.redrive(); await run.pay(1, 45); await run.settle();
  },
  async "slow-retry"(run) {
    await run.start(); await run.redrive("0".repeat(64)); run.clock += 11 * MINUTE; await run.claim(); await run.approve(); await run.claim();
    run.clock += 50_000; await run.heartbeat(1); run.clock += 30_000; await run.advance("evaluating", 1); run.clock += 11 * MINUTE; run.stop(1, 1); await run.recover(); run.send();
    await run.claim("worker-2"); await run.publish(1, 1); await run.finish(2, 3, "worker-2"); await run.publish(2, 3, "worker-2", "other"); await run.publish(2, 1); await run.cancel();
    await run.pay(1, 50); await run.pay(2, 60); await run.settle(); await run.download(2);
  },
  async "cancel-lost-worker"(run) {
    await run.start(); await run.claim(); await run.advance("evaluating", 1); await run.cancel(); await run.publish(1, 1); run.clock += MINUTE; await run.acknowledge(1); run.stop(1, 1); await run.recover(); await run.claim();
    await run.pay(1, 15); await run.settle(); await run.cancel();
  },
  async "too-late-to-redrive"(run) {
    await run.start(); await run.claim(); run.clock += 50 * MINUTE; run.stop(1, 1); await run.recover(); run.clock += 15 * MINUTE; await run.claim(); await run.redrive(); await run.cancel(); await run.pay(1, 25); await run.settle();
  },
  async "conflicts"(run) {
    await run.open(); await run.admit(); await run.approve(); await run.admit(); run.send(); await run.admit({ inputBytes: 0 }); await run.claim();
    await run.advance("publishing", 1); await run.advance("evaluating", 1, "worker-2"); await run.advance("evaluating", 2); await run.advance("evaluating", 1); await run.publish(1, 1); await run.publish(1, 1, "worker-1", "other", `${run.name}-second`);
    await run.publish(1, 1, "worker-1", "other"); await run.publish(2, 1); await run.cost(2, "early", 1); await run.cost(1, "eur", 5, null, "EUR"); await run.pay(1, 100); await run.cost(1, "invoice-1", 101);
    await run.cost(1, "credit", -101, "invoice-1"); await run.cost(1, "credit", -1, "unknown"); await run.cost(1, "credit", -100, "invoice-1"); await run.advance("publishing", 1); run.stop(1, 2);
    await run.advance("completed", 1, "worker-1", `${run.name}-r1`); run.stop(1, 1); await run.advance("completed", 1, "worker-1", `${run.name}-r1`); await run.cancel(); await run.settle(); await run.download(1); await run.download(2);
  },
};

/** Commands in random order with arguments that are often wrong. The review must agree with every answer. */
async function wander(run: Run, random: () => number) {
  const pick = <T,>(items: readonly T[]) => items[Math.floor(random() * items.length)]!;
  await run.open(); run.maxAttempts = 3;
  await runs.attempt({ id: run.attempt(3), runId: `${run.name}-run`, manifestId, parentAttemptId: run.attempt(2), createdAt: new Date(BASE).toISOString() });
  await run.approve(); await run.admit();
  let n = 0, fence = 0, worker = "worker-1";
  for (let step = 0; step < 36; step++) {
    const wrong = random() < 0.12, f = wrong ? pick([fence - 1, fence + 1, 1]) : fence, who = random() < 0.06 ? "worker-2" : worker, at = Math.max(1, random() < 0.1 ? n - 1 : n), safe = Math.max(0, f);
    run.clock += random() < 0.85 ? pick([0, 1000]) : pick([20_000, 59_999, 60_000]);
    if (random() < 0.02) run.clock += pick([15 * MINUTE, 55 * MINUTE]);
    const claim = async () => { worker = pick(["worker-1", "worker-2"]); if (await run.claim(worker, random() < 0.15 ? pick(run.messages) : run.messages.at(-1)) === "accepted") { n++; fence = Number(run.events.at(-1)!.fence); } };
    const recover = async () => { if (await run.recover() === "accepted") fence = Number(run.events.at(-1)!.fence); };
    await pick([claim, claim, claim, recover, recover, () => run.stop(at, safe), () => run.stop(at, safe), () => run.heartbeat(safe, who), () => run.heartbeat(safe, who),
      () => run.advance(pick(["training", "proving", "verifying", "evaluating", "publishing"]), safe, who), () => run.advance("evaluating", safe, who), () => run.advance("publishing", safe, who),
      () => run.advance("completed", safe, who, `${run.name}-r${at}`), () => run.advance("completed", safe, who, `${run.name}-r${at}`), () => run.publish(at, safe, who), () => run.publish(at, safe, who),
      () => run.publish(at, safe, who, pick(["other", `result ${at}`]), pick([`${run.name}-r${at}`, `${run.name}-x`])), () => run.measure({ cpu_millis: pick([1000, 5000, 120_000, 120_001]), cost_micros: pick([1, 2, 3]) }, safe, who),
      () => random() < 0.3 ? run.cancel() : run.admit(), () => run.acknowledge(safe, who), () => run.cost(at, `ref-${pick([1, 2, 3, 4])}`, pick([10, 20]), pick([null, null, "ref-1"]), pick(["USD", "USD", "USD", "EUR"])),
      () => run.cost(at, `cost-${at}`, 30), () => run.settle(), () => run.download(at), () => run.redrive(), () => run.approve()] as (() => unknown)[])();
  }
}

mkdirSync(out, { recursive: true });
if (seed === undefined) for (const [name, play] of Object.entries(scenarios)) { const run = new Run(name); await play(run); await run.write(); }
else {
  let state = Number(seed);
  const random = () => { state = (state * 1_103_515_245 + 12_345) % 2_147_483_648; return state / 2_147_483_648; };
  for (let n = 0; n < Number(amount); n++) { const run = new Run(`random-${seed}-${n}`); await wander(run, random); await run.write(); }
}
await repo.close(); await sql.end();
