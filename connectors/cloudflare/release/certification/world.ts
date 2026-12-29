// A synthetic project for rehearsals. Names, keys, amounts and code are invented. Nothing here reaches a network.
import { createPrivateKey, createPublicKey, sign, verify } from "node:crypto";
import type { KeyObject } from "node:crypto";
import { canonical, digest, later, sha256 } from "../../plans/core.ts";
import type { Json, JsonObject } from "../../plans/core.ts";
import { CATALOGUE } from "../../plans/catalogue.ts";
import type { Capability, Environment } from "../../plans/catalogue.ts";
import { compilePlan, stateDigest } from "../../plans/plan.ts";
import type { ChangePlan, ChangeRequest, Observed } from "../../plans/plan.ts";
import type { HostPolicy, Preflight } from "../../plans/validate.ts";
import { migrationPreflight, readJournal } from "../../changes/state/migrations.ts";
import type { MigrationJournal } from "../../changes/state/migrations.ts";
import { removalPreflight, storagePreflight } from "../../changes/state/resources.ts";
import { edgePreflight } from "../../changes/protected/edge.ts";
import { operationOf } from "../approval.ts";
import type { Approval, Authority, Verified } from "../approval.ts";
import { runJob } from "../engine.ts";
import type { Budget, Ports, Report } from "../engine.ts";
import { Journal, MemoryStore } from "../journal.ts";
import type { Store } from "../journal.ts";
import { buildManifest, verifyManifest } from "../manifest.ts";
import type { Built, File, Identity, Manifest, ReleaseProfile } from "../manifest.ts";
import { releasePreflight } from "../preflight.ts";
import { SimulatedCloud } from "../simulated.ts";
import type { SeedVersion } from "../simulated.ts";

export const START = "2026-01-01T00:00:00Z";
export const PROFILE: ReleaseProfile = {
  schema: "demo.release-manifest/v1",
  components: { dev: ["api", "web"], staging: ["api", "web"], prod: ["api", "web"] },
  databases: { api: "api" },
};
const bytes = (value: string): Uint8Array => new TextEncoder().encode(value);
const file = (path: string, value: string): File => ({ path, bytes: bytes(value) });

/** What the bindings of the two Workers below look like in a Wrangler configuration. */
const CONFIG = {
  a: '{"name":"worker-a","main":"src/index.ts","compatibility_date":"2025-12-01","d1_databases":[{"binding":"DB","database_name":"db-a","database_id":"synthetic"}],"queues":{"producers":[{"binding":"JOBS","queue":"queue-a"}]},"vars":{"MODE":"demo"}}',
  b: '{"name":"worker-b","main":"src/index.ts","compatibility_date":"2025-12-01","services":[{"binding":"API","service":"worker-a"}]}',
};

/** Four files with four kinds of effect: harmless, harmless, a new rule on old rows, and a loss of data. */
export const SQL: readonly File[] = [
  file("0001_init.sql", "-- synthetic\nCREATE TABLE notes (id INTEGER PRIMARY KEY, title TEXT NOT NULL);\n"),
  file("0002_tags.sql", "CREATE TABLE tags (id INTEGER PRIMARY KEY, label TEXT);\nCREATE INDEX tags_label ON tags(label);\n"),
  file("0003_author.sql", "ALTER TABLE notes ADD COLUMN author TEXT;\n"),
  file("0004_unique_title.sql", "CREATE UNIQUE INDEX notes_title ON notes(title);\n"),
  file("0005_drop_tags.sql", "DROP TABLE tags;\n"),
];

const PEOPLE: Readonly<Record<string, { kind: Verified["kind"]; capabilities: readonly Capability[] }>> = {
  reviewer: { kind: "human", capabilities: ["D", "H"] },
  remover: { kind: "human", capabilities: ["X"] },
  planner: { kind: "human", capabilities: ["D", "H", "X"] },
  pipeline: { kind: "service", capabilities: ["D", "H", "X"] },
  assistant: { kind: "model", capabilities: ["D", "H", "X"] },
};
/** Fixed, public and worthless keys, so that two runs sign the same bytes. */
function keyOf(person: string): KeyObject {
  const der = Buffer.concat([Buffer.from("302e020100300506032b657004220420", "hex"), Buffer.from(sha256(`synthetic key of ${person}`), "hex")]);
  return createPrivateKey({ key: der, format: "der", type: "pkcs8" });
}
export interface Envelope {
  readonly signer: string;
  readonly payload: Json;
  readonly signature: string;
}
export function signAs(person: string, payload: unknown): Envelope {
  return { signer: person, payload: payload as Json, signature: sign(null, Buffer.from(canonical(payload)), keyOf(person)).toString("hex") };
}

export class DemoAuthority implements Authority {
  readonly revocations = new Set<string>();
  currentEpoch = 1;
  stop: string | null = null;
  verify(envelope: unknown): Verified | null {
    const { signer, payload, signature } = (envelope ?? {}) as Partial<Envelope>;
    if (typeof signer !== "string" || !Object.hasOwn(PEOPLE, signer) || typeof signature !== "string" || payload === undefined) return null;
    if (!verify(null, Buffer.from(canonical(payload)), createPublicKey(keyOf(signer)), Buffer.from(signature, "hex"))) return null;
    return { principal: signer, ...PEOPLE[signer]!, payload };
  }
  revoked(id: string): boolean {
    return this.revocations.has(id);
  }
  epoch(): number {
    return this.currentEpoch;
  }
  halted(): string | null {
    return this.stop;
  }
}

export interface Options {
  readonly environment?: Environment;
  readonly store?: Store;
  readonly applied?: number;
  readonly rows?: string;
  readonly seedLifecycle?: string | null;
  readonly manifestFor?: Environment;
}

export class World {
  readonly environment: Environment;
  readonly cloud: SimulatedCloud;
  readonly authority = new DemoAuthority();
  readonly journals: Readonly<Record<string, MigrationJournal>> = { "ref-db": readJournal(SQL) };
  readonly manifest: Manifest;
  readonly built: readonly Built[];
  readonly knownGood = new Map<string, Identity>();
  journal: Journal;
  now = START;
  /** Every job that ran here, in order. */
  readonly jobs: string[] = [];
  budget: Budget = { reserve: (_job, microusd) => (microusd > 1_000_000 ? "daily_cap_reached" : null) };
  policy: HostPolicy;
  #approvals = 0;

  constructor(options: Options = {}) {
    const environment = options.environment ?? "dev";
    this.environment = environment;
    this.journal = new Journal(options.store ?? new MemoryStore());
    const applied = options.applied ?? 3;
    const old: Identity = { source_sha: "a".repeat(40), manifest_digest: digest("older release") };
    const seen = (ref: string, kind: string, state: Json, more: Partial<Observed> = {}): Observed => ({
      ref, kind, project: "demo-gefi", environment, manager: "connector:demo", region: null,
      identity: digest(["provider id", ref]), revision: 1, state, dependents: [], ...more,
    });
    const worker = (label: string, version: string): Json => ({
      worker: label, active: [{ version, percent: 100 }], lifecycleDigest: options.seedLifecycle ?? null, observability: true, logpush: false,
    });
    const rule = (id: string, manager: string, action: string, expression: string): Json => ({ id, manager, action, expression, enabled: true });
    const version = (name: string, label: string, more: Partial<SeedVersion> = {}): SeedVersion => ({
      version: name, bundleDigest: digest(`${label} old bundle`), configDigest: digest(`${label} old config`), lifecycleDigest: options.seedLifecycle ?? null,
      bindings: this.bindings(label), databases: label === "worker-a" ? [this.database(2)] : [], secretRevision: 1, release: old, ...more,
    });
    this.cloud = new SimulatedCloud({
      resources: [
        seen("ref-a", "worker", worker("worker-a", "ref-version-a1"), { region: "eu", dependents: ["ref-b"] }),
        seen("ref-b", "worker", worker("worker-b", "ref-version-b1"), { region: "eu" }),
        seen("ref-db", "d1_database", { name: "db-a", region: "eu", readReplication: "disabled", applied: SQL.slice(0, applied).map((item) => item.path) }, { region: "eu", dependents: ["ref-a"] }),
        seen("ref-db-us", "d1_database", { name: "db-us", region: "us", readReplication: "disabled", applied: [] }, { region: "us" }),
        seen("ref-queue", "queue", { name: "queue-a", retentionSeconds: 345600, deliveryDelaySeconds: 0 }, { dependents: ["ref-a"] }),
        seen("ref-queue-other", "queue", { name: "queue-other", retentionSeconds: 60, deliveryDelaySeconds: 0 }, { project: "demo-other" }),
        seen("ref-kv", "kv_namespace", { name: "cache-a" }),
        seen("ref-terraformed", "kv_namespace", { name: "cache-tf" }, { manager: "terraform:edge" }),
        seen("ref-dns", "dns_record", { type: "CNAME", name: "app.demo.example", content: "worker-a.demo.example", ttl: 120, proxied: true }),
        seen("ref-dns-old", "dns_record", { type: "TXT", name: "old.demo.example", content: "unused", ttl: 1, proxied: false }),
        seen("ref-route", "worker_route", { pattern: "app.demo.example/*", worker: "worker-a" }),
        seen("ref-tls", "zone_setting", { setting: "min_tls_version", value: "1.2" }),
        seen("ref-rules", "ruleset", { phase: "http_request_firewall_custom", version: 7, rules: [
          rule("ref-rule-1", "connector:demo", "log", 'http.host eq "app.demo.example"'), rule("ref-rule-2", "terraform:edge", "block", "cf.threat_score gt 40"),
          rule("ref-rule-3", "connector:demo", "managed_challenge", 'http.request.uri.path eq "/admin"')] }),
        seen("ref-access", "access_app", { name: "admin", hostname: "admin.demo.example", policies: ["ref-policy"] }),
        seen("ref-policy", "access_policy", { name: "staff", decision: "allow", include: ["ref-group-staff", "ref-group-operators"], operators: ["ref-group-operators"] }),
        seen("ref-secret", "worker_secret", { worker: "ref-a", name: "SIGNING_SEED", present: true }),
        // The other project uses the same Worker name in its own account.
        seen("ref-foreign", "worker", worker("worker-a", "ref-version-x1"), { project: "demo-other" }),
      ],
      versions: { "ref-a": [version("ref-version-a1", "worker-a")], "ref-b": [version("ref-version-b1", "worker-b")] },
      journals: this.journals,
      rows: { "ref-db": options.rows ?? "INSERT INTO notes (id, title) VALUES (1, 'one'), (2, 'two');" },
    });
    this.knownGood.set("ref-version-a1", old).set("ref-version-b1", old);
    this.built = [
      { component: "api", worker: "worker-a", bundle: [file("index.js", "export default 'api 2';"), file("lib/a.js", "export const a = 2;")], config: bytes(CONFIG.a) },
      { component: "web", worker: "worker-b", bundle: [file("index.js", "export default 'web 2';")], config: bytes(CONFIG.b) },
    ];
    const about = { source_sha: "b".repeat(40), run_id: "42", run_attempt: 1, environment: options.manifestFor ?? environment, wrangler: "0.0.0-synthetic" };
    const migrations = { "worker-a/DB": SQL };
    this.manifest = buildManifest(about, this.built, migrations, PROFILE);
    verifyManifest(this.manifest, about, this.built, migrations, PROFILE);
    this.cloud.release = this.release;
    this.policy = {
      project: "demo-gefi", environment, account: "acct-a", managers: ["connector:demo"], regions: ["eu"],
      enabled: CATALOGUE.map((item) => `${item.kind}.${item.action}`), maxAffected: 8, maxPlanSeconds: 86_400, maxProofAgeSeconds: 86_400,
    };
  }

  get release(): Identity {
    return { source_sha: this.manifest.source_sha, manifest_digest: this.manifest.manifest_digest };
  }
  bindings(label: string): SeedVersion["bindings"] {
    return label === "worker-a"
      ? [{ name: "DB", type: "d1_database", target: "db-a" }, { name: "JOBS", type: "queue", target: "queue-a" }]
      : [{ name: "API", type: "service", target: "worker-a" }];
  }
  database(position: number): SeedVersion["databases"][number] {
    return { ref: "ref-db", position, journalDigest: this.journals["ref-db"]!.prefixes[position]! };
  }

  deploy(label: "worker-a" | "worker-b", traffic: readonly number[], more: JsonObject = {}): Partial<ChangeRequest> {
    const part = this.manifest.components.find((item) => item.worker === label)!;
    return {
      ref: label === "worker-a" ? "ref-a" : "ref-b", kind: "worker", action: "deploy",
      desired: {
        worker: label, sourceSha: this.manifest.source_sha, bundleDigest: part.bundle_sha256, configDigest: part.config_sha256, bindings: this.bindings(label) as unknown as Json, lifecycleDigest: null,
        databases: (label === "worker-a" ? [this.database(3)] : []) as unknown as Json, traffic, ...more,
      },
    };
  }

  /** The whole release in the order of the manifest. */
  releaseOf(traffic: readonly number[], more: JsonObject = {}): readonly Partial<ChangeRequest>[] {
    return [this.deploy("worker-a", traffic, more), { ...this.deploy("worker-b", traffic), dependsOn: ["ref-a"] }];
  }

  /** Compiles a plan against the world as it is now. Missing parts of a change get ordinary values. */
  plan(changes: readonly Partial<ChangeRequest>[], more: JsonObject = {}): ChangePlan {
    const release = changes.some((item) => item.action === "deploy");
    return compilePlan({
      project: "demo-gefi", environment: this.environment, account: "acct-a", actor: "planner", manager: "connector:demo",
      source: { kind: "manual", digest: null }, artifactDigest: release ? this.manifest.manifest_digest : null, costCeilingMicrousd: 500_000,
      dataRecoveryPlan: null, createdAt: this.now, expiresAt: later(this.now, 14_400), ...more,
      changes: changes.map((item) => {
        const seen = this.cloud.observe(item.ref ?? "");
        return { baseDigest: seen === null ? null : stateDigest(seen), desired: null, region: null, dependsOn: [], estimate: { microusd: 1000, source: "synthetic-rates" }, restore: null, retention: null, ...item };
      }),
    }, this.cloud);
  }

  /** One approval for each change, in the order of the plan. */
  approve(plan: ChangePlan, more: Partial<Record<keyof Approval, Json>> = {}): readonly Envelope[] {
    return plan.changes.map((change) => this.approveOne(plan, change.ref, more));
  }
  approveOne(plan: ChangePlan, target: string, more: Partial<Record<keyof Approval, Json>> = {}, person?: string): Envelope {
    const number = ++this.#approvals;
    const change = plan.changes.find((item) => item.ref === target)!;
    return signAs(person ?? (change.capability === "X" ? "remover" : "reviewer"), {
      contract: "gefi.cloudflare.approval.d2", approvalId: `approval-${number}`, planDigest: plan.planDigest,
      target, operation: operationOf(change), baseDigest: change.expected?.digest ?? null, desiredDigest: change.desiredDigest, artifactDigest: plan.artifactDigest,
      project: plan.project, environment: plan.environment, account: plan.account, capability: change.capability, maxCostMicrousd: 500_000,
      recovers: null, epoch: this.authority.currentEpoch, nonce: sha256(`nonce ${number} ${plan.planDigest}`).slice(0, 32),
      issuedAt: this.now, expiresAt: later(this.now, 3600), ...more,
    });
  }

  restore(position: number, more: Partial<NonNullable<ChangeRequest["restore"]>> = {}, target = "ref-db"): NonNullable<ChangeRequest["restore"]> {
    return { database: target, position, backupDigest: digest("backup"), restoredDigest: digest("backup"), testedAt: this.now, testedBy: "operator", ...more };
  }
  retention(target: string, more: Partial<NonNullable<ChangeRequest["retention"]>> = {}): NonNullable<ChangeRequest["retention"]> {
    return { target, holdUntil: null, clearedBy: "records", clearedAt: this.now, ...more };
  }

  preflights(): readonly Preflight[] {
    return [
      releasePreflight({ verified: this.manifest, built: { configs: this.built, target: null }, journals: this.journals, knownGood: new Set(this.knownGood.keys()) }),
      migrationPreflight(this.journals), storagePreflight, removalPreflight, edgePreflight,
    ];
  }
  ports(): Ports {
    return {
      provider: this.cloud, journal: this.journal, authority: this.authority, budget: this.budget, clock: () => this.now,
      policy: this.policy, preflights: this.preflights(), release: this.release, knownGood: this.knownGood,
    };
  }
  run(plan: ChangePlan, envelopes: readonly unknown[] = []): Report {
    if (!this.jobs.includes(plan.planDigest)) this.jobs.push(plan.planDigest);
    const report = runJob(plan, envelopes, this.ports());
    if (report.state === "verified") {
      // Only a full readback makes a version a known good one.
      for (const receipt of this.journal.read(report.job)) {
        if (typeof receipt.facts["version"] === "string") this.knownGood.set(receipt.facts["version"], this.release);
      }
    }
    return report;
  }
  approved(changes: readonly Partial<ChangeRequest>[], more: JsonObject = {}): { plan: ChangePlan; report: Report } {
    const plan = this.plan(changes, more);
    return { plan, report: this.run(plan, this.approve(plan)) };
  }
  wait(seconds: number): void {
    this.now = later(this.now, seconds);
  }
  active(ref: string): string {
    const state = this.cloud.observe(ref)?.state as { active?: readonly { version: string; percent: number }[] } | undefined;
    return (state?.active ?? []).map((item) => `${/ref-version-[ab]1$/.test(item.version) ? "old" : "new"}:${item.percent}`).join(" ");
  }
}

/** Ends the process, as far as the engine can tell, before or after the nth receipt is stored. */
export class CrashingStore implements Store {
  readonly #inner: Store;
  readonly #at: number;
  readonly #when: "before" | "after";
  #count = 0;
  constructor(inner: Store, at: number, when: "before" | "after") {
    this.#inner = inner;
    this.#at = at;
    this.#when = when;
  }
  putOnce(key: string, value: string): boolean {
    const hit = key.startsWith("jobs/") && ++this.#count === this.#at;
    if (hit && this.#when === "before") throw new Crash("process ended");
    const done = this.#inner.putOnce(key, value);
    if (hit) throw new Crash("process ended");
    return done;
  }
  get(key: string): string | null {
    return this.#inner.get(key);
  }
  list(folder: string): readonly string[] {
    return this.#inner.list(folder);
  }
}
export class Crash extends Error {}
