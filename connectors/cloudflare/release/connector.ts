// Carries an approved release through Session A's connector: one plan, one approval and one `cf_deploy` for each Worker.
//
// It covers a release whose Workers each move to the new version in one step. Session B's policy compares every request of
// a call with the one state in the plan, so a gradual rollout does not fit into one call yet. `publish` refuses it.
import { ConnectorError } from "../index.ts";
import type { HandlerScope, HostContext, Json, PlanPort, ResourceBinding, ToolHandlers } from "../index.ts";
import { digest, Refusal, same, sha256 } from "../plans/core.ts";
import type { JsonObject } from "../plans/core.ts";
import { parseJsonc, readWranglerConfig } from "../plans/imports.ts";
import { intact } from "../plans/plan.ts";
import type { ChangePlan, Inventory } from "../plans/plan.ts";
import type { Validation } from "../plans/validate.ts";
import type { Store } from "./journal.ts";
import { checkReadback, treeDigest } from "./manifest.ts";
import type { Built, Identity } from "./manifest.ts";

interface Serving {
  readonly version: string;
  readonly percent: number;
}
/** What the host knows about this project in Session B's terms. */
export interface Site {
  readonly profileDigest: string;
  readonly resourceKey: (ref: string) => string;
  /** The `--env` of the build, or null for the top level of the configuration. */
  readonly target: string | null;
}
export interface Part {
  readonly planDigest: string;
  readonly ref: string;
  readonly worker: string;
  readonly bundleDigest: string;
}
interface Entry extends Part {
  readonly document: JsonObject;
  readonly body: Json;
  readonly identity: Identity;
  /** The parts of the release in their order, this one included. */
  readonly release: readonly string[];
}

/** The form that Session B's redactor lets through. Any other text of this length is screened as a possible secret. */
const handle = (...parts: readonly string[]): string => `ref_${digest(parts).slice(0, 40)}`;
/** A handle for a Worker version. It says nothing about the account or the provider's own identifier. */
export const versionRef = (worker: Pick<ResourceBinding, "accountId" | "nativeId">, id: string): string =>
  handle("version", worker.accountId, worker.nativeId, id);
/** The state that a deployment replaces: which versions serve, and how much. */
export const servingDigest = (worker: string, active: readonly Serving[]): string =>
  digest({ worker, active: active.map(({ version, percent }) => ({ version, percent })).sort((a, b) => (a.version < b.version ? -1 : 1)) });

export class ReleaseBook {
  readonly #entries = new Map<string, Entry>();
  readonly #store: Store;
  readonly #approved: (planDigest: string) => boolean;

  /** `approved` answers whether a valid approval for this exact plan is on record now. The host records them. */
  constructor(store: Store, approved: (planDigest: string) => boolean) {
    this.#store = store;
    this.#approved = approved;
  }

  /** One plan for each Worker. Each of them commits to the whole release, so none can be used in another one. */
  publish(plan: ChangePlan, validation: Validation, inventory: Inventory, built: readonly Built[], identity: Identity, site: Site): readonly Part[] {
    intact(plan);
    if (validation.planDigest !== plan.planDigest || !validation.valid) throw new Refusal("validation_failed", "only a plan without blockers is published");
    const made = plan.changes.map((change): Omit<Entry, "release"> => {
      if (change.kind !== "worker" || change.action !== "deploy") throw new Refusal("connector_plan_unsupported", "this path deploys Workers only");
      const desired = change.desired as unknown as { worker: string; bundleDigest: string; configDigest: string; traffic: readonly number[]; bindings: Json };
      if (desired.traffic.length !== 1) throw new Refusal("gradual_rollout_unsupported", "the policy compares one state for each call");
      const files = built.find((item) => item.worker === desired.worker);
      if (files === undefined || treeDigest(files.bundle) !== desired.bundleDigest || sha256(files.config) !== desired.configDigest) throw new Refusal("artifact_differs", "these are not the bytes of the plan");
      const { active } = change.expected!.state as unknown as { active: readonly Serving[] };
      const current = inventory.versions(change.ref).find((item) => item.version === active[0]!.version);
      if (current === undefined || !same(current.bindings as unknown as Json, desired.bindings)) throw new Refusal("binding_change_unsupported", "this path takes the bindings over from the version in use");
      const document: JsonObject = {
        contract: "gefi.cloudflare.plan.v1", project: plan.project, environment: plan.environment, profile_digest: site.profileDigest,
        operation: "deploy", kind: "worker", ref: change.ref, resource_key: site.resourceKey(change.ref),
        base_state_digest: servingDigest(desired.worker, active),
        desired_state_digest: digest({ release: plan.planDigest, ref: change.ref, desired: change.desiredDigest }),
        artifact_digest: desired.bundleDigest, max_cost_microusd: change.estimate!.microusd, created_at: plan.createdAt, expires_at: plan.expiresAt,
      };
      return { planDigest: digest(document), ref: change.ref, worker: desired.worker, bundleDigest: desired.bundleDigest, document, body: uploadBody(files, site.target, desired.bindings), identity };
    });
    const release = made.map((item) => item.planDigest);
    for (const item of made) this.#entries.set(item.planDigest, { ...item, release });
    return made.map(({ planDigest, ref, worker, bundleDigest }) => ({ planDigest, ref, worker, bundleDigest }));
  }

  /** What a reviewer signs. The host reads it here, because the port below refuses it until all approvals are there. */
  document(planDigest: string): JsonObject | null {
    return this.#entries.get(planDigest)?.document ?? null;
  }

  /**
   * Session A asks here before the policy does. So a call that comes too early is refused while its approval is still
   * unused. No Worker is released before all have an approval, or before the ones ahead of it were found healthy.
   */
  readonly plans: PlanPort = {
    get: async (context: HostContext, planDigest: string): Promise<Json | null> => {
      const entry = this.#entries.get(planDigest);
      if (entry === undefined || entry.document["project"] !== context.project) return null;
      if (this.#deployed(planDigest) !== null) return entry.document; // A repeated call gets its stored answer.
      if (!entry.release.every((item) => this.#deployed(item) !== null || this.#approved(item))) throw new ConnectorError("approval_required");
      const ahead = entry.release.slice(0, entry.release.indexOf(planDigest));
      if (!ahead.every((item) => this.#store.get(`healthy/${item}`) !== null)) throw new ConnectorError("in_progress");
      return entry.document;
    },
  };

  /** The answer of the new version on `/health`, which the host fetches. It opens the way for the next Worker. */
  confirm(planDigest: string, body: unknown): string {
    const entry = this.#entries.get(planDigest);
    if (entry === undefined || this.#deployed(planDigest) === null) return "not_deployed";
    const verdict = checkReadback(body, entry.identity);
    if (verdict === "match") this.#store.putOnce(`healthy/${planDigest}`, "match");
    return verdict;
  }

  #deployed(planDigest: string): string | null {
    return this.#store.get(`deployed/${planDigest}`);
  }

  readonly handlers: ToolHandlers = {
    cf_deploy: async (input, scope) => {
      const entry = this.#entries.get(input.planDigest);
      if (entry === undefined || input.bundleDigest !== entry.bundleDigest) throw new ConnectorError("plan_changed");
      const target = scope.resolve(entry.ref);
      if (target === undefined || target.kind !== "worker" || target.nativeId !== entry.worker) throw new ConnectorError("resource_not_assigned");
      const before = await serving(scope, target);
      // Bindings and secrets are taken over from the newest upload. That is only right while it is the version in use.
      if (before.length !== 1 || before[0]!.version !== versionRef(target, await newestUpload(scope, target))) throw new ConnectorError("source_changed");
      const uploaded = await scope.gateway.mutate("workers.versions.create", {
        target, observedDigest: servingDigest(entry.worker, before), query: { bindings_inherit: "strict" }, body: entry.body,
      });
      const id = field(uploaded.value, "id");
      const between = await serving(scope, target);
      await scope.gateway.mutate("workers.deployments.create", {
        target, observedDigest: servingDigest(entry.worker, between), body: { strategy: "percentage", versions: [{ version_id: id, percentage: 100 }] },
      });
      const version = versionRef(target, id);
      if (!same(await serving(scope, target), [{ version, percent: 100 }])) throw new ConnectorError("source_changed"); // Reported as an unknown outcome.
      this.#store.putOnce(`deployed/${entry.planDigest}`, version);
      return {
        data: { jobRef: handle("job", entry.planDigest), targetVersion: version, verificationRef: null },
        // Active is not healthy. The host asks the new version itself and calls `confirm`.
        coverage: { nextCursor: null, gaps: ["health_not_checked"], complete: false },
      };
    },
  };
}

function field(value: Json, key: string): string {
  const found = (value as JsonObject | null)?.[key];
  if (typeof found !== "string" || found === "") throw new ConnectorError("provider_schema_changed");
  return found;
}

/** The entry with the highest rank. Anything that leaves the question open is refused. */
async function newest(scope: HandlerScope, target: ResourceBinding, operation: string, rank: (item: JsonObject) => unknown): Promise<JsonObject> {
  const { items, coverage } = await scope.gateway.list(operation, { target }, { limit: 100 }, (item) => ({ key: field(item, "id"), value: item as JsonObject }));
  const ranks = items.map(rank);
  if (items.length === 0 || ranks.some((at) => typeof at !== "number" || !Number.isFinite(at))) throw new ConnectorError("provider_schema_changed");
  const numbers = ranks as number[];
  const top = Math.max(...numbers);
  // A longer list is fine as long as it visibly starts with the newest entry.
  const newestFirst = numbers.every((at, index) => index === 0 || at < numbers[index - 1]!);
  if (coverage.gaps.length > 0 || (!coverage.complete && !newestFirst) || numbers.filter((at) => at === top).length !== 1) throw new ConnectorError("coverage_incomplete");
  return items[numbers.indexOf(top)]!;
}

async function serving(scope: HandlerScope, target: ResourceBinding): Promise<readonly Serving[]> {
  const deployment = await newest(scope, target, "workers.deployments.list", (item) => Date.parse(String(item["created_on"])));
  const versions = deployment["versions"];
  if (!Array.isArray(versions)) throw new ConnectorError("provider_schema_changed");
  return (versions as JsonObject[]).map((item) => {
    if (typeof item["percentage"] !== "number") throw new ConnectorError("provider_schema_changed");
    return { version: versionRef(target, field(item, "version_id")), percent: item["percentage"] };
  });
}

const newestUpload = async (scope: HandlerScope, target: ResourceBinding): Promise<string> =>
  field(await newest(scope, target, "workers.versions.list", (item) => item["number"]), "id");

const MODULE: Readonly<Record<string, string>> = {
  js: "application/javascript+module", mjs: "application/javascript+module", wasm: "application/wasm", txt: "text/plain", html: "text/plain",
  sql: "text/plain", bin: "application/octet-stream", map: "application/source-map",
};

/** The upload for one built Worker. Its bindings are inherited: `publish` has checked that they do not change. */
function uploadBody(files: Built, target: string | null, planned: Json): Json {
  const source = new TextDecoder().decode(files.config);
  const config = readWranglerConfig(source, target);
  if (config.worker !== files.worker || !same(config.bindings as unknown as Json, planned)) throw new Refusal("artifact_differs", "the configuration is not that of the plan");
  const root = parseJsonc(source) as JsonObject;
  const own = target === null ? root : ((root["env"] as JsonObject)[target] as JsonObject);
  const setting = (key: string): Json | undefined => own[key] ?? root[key];
  // The version endpoint takes none of these, so the new version would silently run without them.
  for (const key of ["placement", "limits", "assets"]) if (setting(key) !== undefined) throw new Refusal("upload_setting_unsupported", `${key} cannot be sent with a version`);
  const main = String(setting("main") ?? "").split("/").at(-1)!.replace(/\.[cm]?tsx?$/, ".js");
  if (!files.bundle.some((file) => file.path === main)) throw new Refusal("main_module_missing", "the bundle does not hold the main module");
  const date = setting("compatibility_date");
  if (typeof date !== "string") throw new Refusal("compatibility_date_missing", "without a date the provider falls back to its oldest behaviour");
  const vars = Object.entries((own["vars"] ?? {}) as JsonObject).map(([name, value]) =>
    typeof value === "string" ? { type: "plain_text", name, text: value } : { type: "json", name, json: value });
  return {
    metadata: {
      main_module: main, compatibility_date: date, compatibility_flags: setting("compatibility_flags") ?? [],
      bindings: [...config.bindings.map(({ name }) => ({ type: "inherit", name })), ...vars], keep_bindings: ["secret_text", "secret_key"],
    },
    files: files.bundle.filter((file) => file.path !== "README.md").map((file) => { // Wrangler writes one next to its output.
      const type = MODULE[file.path.split(".").at(-1)!];
      if (type === undefined) throw new Refusal("module_type_unknown", "a file of the bundle has no known module type");
      return { name: file.path, type, base64: Buffer.from(file.bytes).toString("base64") };
    }),
  };
}
