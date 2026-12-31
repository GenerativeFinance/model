// Rehearses the release of a build that already lies on disk. It starts no process and runs no Wrangler, not even dry.
// The folder is the one that GeFi's `verify` job stores: <root>/<environment>/{release-manifest.json,bundles,configs}.
import { existsSync, lstatSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { canonical, digest, later, Refusal, sha256 } from "../../plans/core.ts";
import type { Json, JsonObject } from "../../plans/core.ts";
import { CATALOGUE } from "../../plans/catalogue.ts";
import type { Environment } from "../../plans/catalogue.ts";
import { readWranglerConfig } from "../../plans/imports.ts";
import { compilePlan, stateDigest } from "../../plans/plan.ts";
import type { ChangePlan, ChangeRequest, Observed } from "../../plans/plan.ts";
import { validatePlan } from "../../plans/validate.ts";
import type { HostPolicy } from "../../plans/validate.ts";
import { migrationPreflight, readJournal } from "../../changes/state/migrations.ts";
import type { MigrationJournal } from "../../changes/state/migrations.ts";
import { removalPreflight, storagePreflight } from "../../changes/state/resources.ts";
import { operationOf } from "../approval.ts";
import { composeRelease, targetOf } from "../compose.ts";
import type { Target } from "../compose.ts";
import { runJob } from "../engine.ts";
import type { Ports, Report } from "../engine.ts";
import { Journal, MemoryStore } from "../journal.ts";
import type { Store } from "../journal.ts";
import { readBundle, verifyManifest } from "../manifest.ts";
import type { Built, File, Identity, Manifest, ReleaseProfile } from "../manifest.ts";
import { releasePreflight } from "../preflight.ts";
import { withRecoveryDependencies } from "../recovery.ts";
import { SimulatedCloud } from "../simulated.ts";
import type { SeedVersion } from "../simulated.ts";
import { Crash, CrashingStore, DemoAuthority, signAs, START } from "./world.ts";

export interface BuildPlace {
  readonly root: string;
  /** The checkout's folder of Worker sources. The build holds no SQL, so migrations are read from there. */
  readonly workers: string;
  readonly profile: ReleaseProfile;
  readonly target: Target;
  readonly expected: { readonly source_sha: string; readonly run_id: string; readonly run_attempt: number; readonly environment: string };
}
export interface Build {
  readonly manifest: Manifest;
  readonly built: readonly Built[];
  readonly migrations: Readonly<Record<string, readonly File[]>>;
}

const NAME = /^[a-z0-9][a-z0-9-]*$/;

/** Only names from the profile become paths. The manifest is untrusted until its bytes were compared. */
export function readBuild(place: BuildPlace): Build {
  const { root, workers, profile, expected } = place;
  const order = Object.hasOwn(profile.components, expected.environment) ? profile.components[expected.environment]! : null;
  if (order === null || !NAME.test(expected.environment)) throw new Refusal("environment_invalid", "the profile has no such environment");
  if (![...order, ...Object.values(profile.databases)].every((name) => NAME.test(name))) throw new Refusal("components_invalid", "a name in the profile is not a folder name");
  const base = join(root, expected.environment);
  const regular = (path: string): Uint8Array => {
    if (!existsSync(path) || !lstatSync(path).isFile()) throw new Refusal("artifact_missing", "a file of the build is missing or not a regular file");
    return readFileSync(path);
  };
  const folder = (path: string, code: string): File[] => {
    if (!existsSync(path) || !lstatSync(path).isDirectory()) throw new Refusal(code, "a folder of the build is missing");
    return readBundle(path);
  };
  let manifest: Manifest;
  try {
    manifest = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(regular(join(base, "release-manifest.json")))) as Manifest;
  } catch (error) {
    if (error instanceof Refusal) throw error;
    throw new Refusal("manifest_invalid", "the manifest is not JSON");
  }
  if (manifest === null || typeof manifest !== "object" || !Array.isArray(manifest.components) || typeof manifest.d1_migrations !== "object" || manifest.d1_migrations === null) {
    throw new Refusal("manifest_invalid", "not a release manifest");
  }
  const built = order.map((component): Built => ({
    component, worker: String(manifest.components.find((item) => item?.component === component)?.worker ?? ""),
    bundle: folder(join(base, "bundles", component), "bundle_missing"), config: regular(join(base, "configs", component, "wrangler.jsonc")),
  }));
  const migrations = Object.fromEntries(built.filter((item) => Object.hasOwn(profile.databases, item.component)).map((item) =>
    [`${item.worker}/DB`, folder(join(workers, profile.databases[item.component]!, "migrations"), "migrations_missing").filter((file) => file.path.endsWith(".sql") && !file.path.includes("/"))]));
  verifyManifest(manifest, expected, built, migrations, profile);
  return { manifest, built, migrations };
}

const OLD: Identity = { source_sha: "0".repeat(40), manifest_digest: digest("the release before") };
const outcome = (report: Report): string => (report.waiting === null ? `${report.state}:${report.reason}` : `${report.state}:waits_${report.waiting}`);

/** An invented account in which every Worker of the build already runs an older version and every binding has its target. */
class Stage {
  readonly cloud: SimulatedCloud;
  readonly changes: readonly Partial<ChangeRequest>[];
  readonly back: readonly Pick<ChangeRequest, "ref" | "kind" | "action" | "desired">[];
  readonly #journals: Readonly<Record<string, MigrationJournal>>;
  readonly #build: Build;
  readonly #target: Target;
  readonly #authority = new DemoAuthority();
  readonly #policy: HostPolicy;
  readonly knownGood = new Map<string, Identity>();

  constructor(build: Build, place: BuildPlace, traffic: readonly number[]) {
    this.#build = build;
    this.#target = place.target;
    const environment = place.expected.environment as Environment;
    const configs = build.built.map((item) => readWranglerConfig(new TextDecoder().decode(item.config), targetOf(place.target, item.component)));
    const refOf = (kind: string, name: string): string => `ref-${sha256(`${kind} ${name}`).slice(0, 12)}`;
    const journals: Record<string, MigrationJournal> = {};
    const databases: Record<string, { ref: string; journal: MigrationJournal }> = {};
    build.manifest.components.forEach((part, index) => {
      const files = build.migrations[`${part.worker}/DB`];
      const own = configs[index]!.databases.find((item) => item.binding === "DB");
      if (files === undefined || own === undefined) return;
      const ref = refOf("d1_database", own.name);
      const journal = readJournal(files);
      if (Object.hasOwn(databases, own.name) && databases[own.name]!.journal.digest !== journal.digest) throw new Refusal("databases_invalid", "two components bring different files for one database");
      databases[own.name] = { ref, journal };
      journals[ref] = journal;
    });
    this.#journals = journals;
    const refs = Object.fromEntries(build.manifest.components.map((part) => [part.worker, refOf("worker", part.worker)]));
    const composed = composeRelease({ ...build, expected: place.expected, profile: place.profile, target: place.target, refs, databases, traffic });
    const resources = new Map<string, Observed>();
    const add = (kind: string, name: string, state: Json): void => {
      const ref = refOf(kind, name);
      if (!resources.has(ref)) resources.set(ref, { ref, kind, project: "demo-gefi", environment, manager: "connector:demo", region: null, identity: digest(["provider id", ref]), revision: 1, state, dependents: [] });
    };
    const versions: Record<string, SeedVersion[]> = {};
    composed.forEach((change) => {
      const wanted = change.desired as unknown as SeedVersion & { worker: string };
      const version = `ref-version-${change.ref.slice(4)}-old`;
      add("worker", wanted.worker, { worker: wanted.worker, active: [{ version, percent: 100 }], lifecycleDigest: wanted.lifecycleDigest, observability: true, logpush: false });
      versions[change.ref] = [{
        version, bundleDigest: digest(`old ${wanted.worker}`), configDigest: wanted.configDigest, lifecycleDigest: wanted.lifecycleDigest,
        bindings: wanted.bindings, databases: wanted.databases, secretRevision: 1, release: OLD,
      }];
      this.knownGood.set(version, OLD);
    });
    for (const { bindings } of configs) for (const { type, target } of bindings) {
      if (type === "durable_object") continue;
      if (type === "service") add("worker", target, { worker: target, active: [{ version: "ref-version-elsewhere", percent: 100 }], lifecycleDigest: null, observability: true, logpush: false });
      else add(type, target, type === "d1_database" ? { name: target, region: null, readReplication: "disabled", applied: databases[target]?.journal.migrations.map((item) => item.name) ?? [] } : { name: target });
    }
    this.cloud = new SimulatedCloud({ resources: [...resources.values()], versions, journals });
    this.cloud.release = this.release;
    // Every binding between two Workers of the build has to appear in the plan.
    this.changes = composed.map((change) => ({
      ...change, dependsOn: [...new Set([...(change.dependsOn ?? []), ...(change.desired as unknown as SeedVersion).bindings.filter((item) => item.type === "service" && Object.hasOwn(refs, item.target)).map((item) => refs[item.target]!)])].filter((ref) => ref !== change.ref),
    }));
    this.back = [...composed].reverse().map((change) => ({ ref: change.ref, kind: "worker", action: "rollback", desired: { worker: (change.desired as { worker: string }).worker, version: versions[change.ref]![0]!.version } }));
    this.#policy = {
      project: "demo-gefi", environment, account: "acct-a", managers: ["connector:demo"], regions: ["eu", "us"],
      enabled: CATALOGUE.map((item) => `${item.kind}.${item.action}`), maxAffected: 100, maxPlanSeconds: 86_400, maxProofAgeSeconds: 86_400,
    };
  }
  get release(): Identity {
    return { source_sha: this.#build.manifest.source_sha, manifest_digest: this.#build.manifest.manifest_digest };
  }
  plan(changes: readonly Partial<ChangeRequest>[]): ChangePlan {
    const deploys = changes.some((item) => item.action === "deploy");
    return compilePlan({
      project: "demo-gefi", environment: this.#policy.environment, account: "acct-a", actor: "planner", manager: "connector:demo", source: { kind: "manual", digest: null },
      artifactDigest: deploys ? this.#build.manifest.manifest_digest : null, costCeilingMicrousd: 500_000, dataRecoveryPlan: null, createdAt: START, expiresAt: later(START, 14_400),
      changes: changes.map((item) => ({ desired: null, region: null, dependsOn: [], estimate: { microusd: 1000, source: "synthetic-rates" }, restore: null, retention: null, ...item, baseDigest: stateDigest(this.cloud.observe(item.ref!)!) }) as ChangeRequest),
    }, this.cloud);
  }
  ports(store: Store): Ports {
    return {
      provider: this.cloud, journal: new Journal(store), authority: this.#authority, clock: () => START, policy: this.#policy, budget: { reserve: () => null },
      preflights: [releasePreflight({ verified: this.#build.manifest, built: { configs: this.#build.built, target: this.#target }, journals: this.#journals, knownGood: new Set(this.knownGood.keys()) }), migrationPreflight(this.#journals), storagePreflight, removalPreflight],
      release: this.release, knownGood: this.knownGood,
    };
  }
  blockers(plan: ChangePlan): readonly string[] {
    return validatePlan(plan, this.cloud, this.#policy, START, this.ports(new MemoryStore()).preflights).blockers.map((item) => item.code);
  }
  approve(plan: ChangePlan): readonly unknown[] {
    return plan.changes.map((change, index) => signAs("reviewer", {
      contract: "gefi.cloudflare.approval.d2", approvalId: `approval-${index + 1}`, planDigest: plan.planDigest, target: change.ref, operation: operationOf(change),
      baseDigest: change.expected?.digest ?? null, desiredDigest: change.desiredDigest, artifactDigest: plan.artifactDigest, project: plan.project, environment: plan.environment,
      account: plan.account, capability: change.capability, maxCostMicrousd: 500_000, recovers: null, epoch: 1, nonce: sha256(`nonce ${index} ${plan.planDigest}`).slice(0, 32),
      issuedAt: START, expiresAt: later(START, 3600),
    }));
  }
  serving(): JsonObject {
    return Object.fromEntries(this.changes.map((change) => {
      const { worker, active } = this.cloud.observe(change.ref!)!.state as unknown as { worker: string; active: readonly { version: string; percent: number }[] };
      return [worker, active.map((item) => `${item.version.endsWith("-old") ? "old" : "new"}:${item.percent}`).join(" ")];
    }));
  }
  repeated(): number {
    return [...this.cloud.effects.values()].filter((count) => count > 1).length;
  }
}

export interface BuildRehearsal {
  readonly contract: "gefi.cloudflare.build-rehearsal.d1";
  readonly integration: "simulated";
  readonly qualifies: false;
  readonly manifestDigest: string;
  readonly environment: string;
  readonly planDigest: string;
  readonly blockers: readonly string[];
  readonly release: JsonObject;
  /**
   * `completed` ended as the undisturbed release did. `stopped` had recorded a command as sent, and nobody can say whether
   * it was. The job then names the step for a person and sends nothing again. The two have to add up to `run`.
   */
  readonly interruptions: { readonly run: number; readonly completed: number; readonly stopped: number; readonly repeatedEffects: number };
  readonly rollback: JsonObject;
  /** What was not done. A reader must not take this record for a deployment or for a build. */
  readonly notRun: readonly string[];
  readonly digest: string;
}

/** Plans the build, releases it in memory, ends the process at every receipt once, and then goes back. */
export function rehearseBuild(place: BuildPlace, traffic: readonly number[] = [10, 50, 100]): BuildRehearsal {
  const build = readBuild(place);
  const stage = new Stage(build, place, traffic);
  const plan = stage.plan(stage.changes);
  const blockers = stage.blockers(plan);
  const store = new MemoryStore();
  const report = runJob(plan, stage.approve(plan), stage.ports(store));
  const release = { end: outcome(report), serving: stage.serving(), commands: stage.cloud.commands, receipts: report.receipts };
  let run = 0;
  let completed = 0;
  let stopped = 0;
  let repeatedEffects = 0;
  let rollback: JsonObject = { end: "not_run" };
  if (report.state === "verified") {
    for (let at = 1; at <= report.receipts; at++) for (const when of ["before", "after"] as const) {
      const again = new Stage(build, place, traffic);
      const same = again.plan(again.changes);
      const approvals = again.approve(same);
      const kept = new MemoryStore();
      try {
        runJob(same, approvals, again.ports(new CrashingStore(kept, at, when)));
        throw new Error("the interruption did not happen");
      } catch (error) {
        if (!(error instanceof Crash)) throw error;
      }
      run++;
      const after = runJob(same, approvals, again.ports(kept));
      if (after.state === "verified" && canonical(again.serving()) === canonical(release.serving) && again.cloud.commands === release.commands) completed++;
      else if (after.state === "failed" && after.unresolved.length === 1 && again.cloud.commands < release.commands) stopped++;
      repeatedEffects += again.repeated();
    }
    const way = stage.plan(withRecoveryDependencies(plan, stage.back));
    const done = runJob(way, stage.approve(way), stage.ports(store));
    rollback = { end: outcome(done), serving: stage.serving(), dataRestored: done.claims.dataRestored };
  }
  const body = {
    contract: "gefi.cloudflare.build-rehearsal.d1", integration: "simulated", qualifies: false, manifestDigest: build.manifest.manifest_digest, environment: place.expected.environment,
    planDigest: plan.planDigest, blockers, release, interruptions: { run, completed, stopped, repeatedEffects }, rollback,
    notRun: ["wrangler build or dry run", "upload to a provider", "traffic on a provider", "remote migration", "independent review"],
  } as const;
  return { ...body, digest: digest(body) };
}
