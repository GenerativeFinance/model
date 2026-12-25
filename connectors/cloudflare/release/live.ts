// The provider that the engine sees when it works through Session A's gateway. It lives for one call and one resource.
import { ConnectorError } from "../index.ts";
import type { HandlerScope, Json, ResourceBinding } from "../index.ts";
import { digest, sha256 } from "../plans/core.ts";
import type { JsonObject } from "../plans/core.ts";
import type { Inventory, Observed, PlannedChange, Version } from "../plans/plan.ts";
import { familyOf, field } from "./families.ts";
import type { Family } from "./families.ts";
import { NotAsked, Rejected } from "./provider.ts";
import type { Answered, Command, LiveProvider } from "./provider.ts";

export interface Serving {
  readonly version: string;
  readonly percent: number;
}
/** The version that the first step of a plan uploads. Its real name is not known when a person approves the plan. */
export const UPLOADED = "$step:0";

/** The form that Session B's redactor lets through. Any other text of this length is screened as a possible secret. */
export const handle = (...parts: readonly string[]): string => `ref_${digest(parts).slice(0, 40)}`;
/** A handle for a Worker version. It says nothing about the account or the provider's own identifier. */
export const versionRef = (worker: Pick<ResourceBinding, "accountId" | "nativeId">, id: string): string =>
  handle("version", worker.accountId, worker.nativeId, id);
/** The state that a deployment replaces: which versions serve, and how much. */
export const servingDigest = (worker: string, active: readonly Serving[]): string =>
  digest({ worker, active: active.map(({ version, percent }) => ({ version, percent })).sort((a, b) => (a.version < b.version ? -1 : 1)) });
/** The state of anything else, over the fields that the change covers. */
export const settingDigest = (kind: string, state: JsonObject): string => digest({ kind, state });
export const deploymentBody = (versions: readonly Serving[]): Json =>
  ({ strategy: "percentage", versions: versions.map(({ version, percent }) => ({ version_id: version, percentage: percent })) });
export const bodyDigest = (body: Json): string => sha256(JSON.stringify(body));

/** The entry with the highest rank comes first. Anything that leaves the question open is refused. */
async function ranked(scope: HandlerScope, target: ResourceBinding, operation: string, rank: (item: JsonObject) => unknown): Promise<readonly JsonObject[]> {
  const { items, coverage } = await scope.gateway.list(operation, { target }, { limit: 100 }, (item) => ({ key: String(field(item, "id", "string")), value: item as JsonObject }));
  const lines = items.map((item) => ({ item, at: rank(item) }));
  if (lines.length === 0 || lines.some(({ at }) => typeof at !== "number" || !Number.isFinite(at))) throw new ConnectorError("provider_schema_changed");
  const numbers = lines.map(({ at }) => at as number);
  // A longer list is fine as long as it visibly starts with the newest entry.
  const newestFirst = numbers.every((at, index) => index === 0 || at < numbers[index - 1]!);
  if (coverage.gaps.length > 0 || (!coverage.complete && !newestFirst) || new Set(numbers).size !== numbers.length) throw new ConnectorError("coverage_incomplete");
  return lines.sort((a, b) => (b.at as number) - (a.at as number)).map(({ item }) => item);
}

/**
 * An upload takes its bindings and secrets over from the upload before it. This follows that back through the uploads that
 * this connector made. Two versions with one origin therefore have the same bindings and secrets. An upload by anybody
 * else has no origin but itself.
 */
export interface Origins {
  readonly of: (version: string) => string;
  readonly note: (version: string, from: string) => void;
}

export class GatewayProvider implements LiveProvider {
  /** Session A refuses every transport that is not a mock, so nothing behind this gateway is real. */
  readonly simulated = true as const;
  /** Operations that were sent in this call. The gateway takes each of them once. */
  readonly sent = new Set<string>();
  readonly #scope: HandlerScope;
  readonly #target: ResourceBinding;
  readonly #change: PlannedChange;
  readonly #inventory: Inventory;
  readonly #upload: Json;
  readonly #origins: Origins;
  readonly #family: Family | null;
  /** Handles of versions and the provider's names for them, newest upload first. */
  #versions = new Map<string, string>();
  #uploaded: string | null;
  #seen: Observed | null = null;
  #state = "";

  /** `uploaded` is the version that an earlier call of this job uploaded, from its receipts. */
  constructor(parts: { scope: HandlerScope; target: ResourceBinding; change: PlannedChange; inventory: Inventory; upload: Json; uploaded: string | null; origins: Origins }) {
    this.#scope = parts.scope;
    this.#target = parts.target;
    this.#change = parts.change;
    this.#inventory = parts.inventory;
    this.#upload = parts.upload;
    this.#origins = parts.origins;
    this.#uploaded = parts.uploaded;
    this.#family = ["deploy", "rollback"].includes(parts.change.action) ? null : familyOf(parts.change);
  }

  /** Reads the one resource of this call. Everything else in the inventory stays as the host last saw it. */
  async refresh(ref: string): Promise<void> {
    if (ref !== this.#change.ref) return;
    this.#seen = null;
    const known = this.#inventory.observe(ref);
    let state: JsonObject;
    if (this.#family !== null) {
      const raw = await this.#family.read(this.#scope, this.#target);
      state = this.#family.state(raw);
      // Session B's policy computes the same digest from the same answer.
      this.#state = settingDigest(this.#change.kind, state);
    } else {
      const versions = await ranked(this.#scope, this.#target, "workers.versions.list", (item) => item["number"]);
      this.#versions = new Map(versions.map((item) => [versionRef(this.#target, item["id"] as string), item["id"] as string]));
      const active = await this.#serving();
      this.#state = servingDigest(this.#target.nativeId, active.map((item) => (item.version === this.#uploaded ? { ...item, version: UPLOADED } : item)));
      // The new version first, as the engine writes it down. The provider promises no order.
      state = { active: active.toSorted((a, b) => Number(b.version === this.#uploaded) - Number(a.version === this.#uploaded)) as unknown as Json };
    }
    this.#seen = known === null ? null : { ...known, state: { ...(known.state as JsonObject), ...state } };
  }
  async #serving(): Promise<readonly Serving[]> {
    const [deployment] = await ranked(this.#scope, this.#target, "workers.deployments.list", (item) => Date.parse(String(item["created_on"])));
    const versions = deployment!["versions"];
    if (!Array.isArray(versions)) throw new ConnectorError("provider_schema_changed");
    return (versions as JsonObject[]).map((item) => {
      const id = String(field(item, "version_id", "string"));
      const version = versionRef(this.#target, id);
      this.#versions.set(version, id);
      return { version, percent: field(item, "percentage", "number") as number };
    });
  }

  observe(ref: string): Observed | null {
    return ref === this.#change.ref ? this.#seen : this.#inventory.observe(ref);
  }
  named(kind: string, name: string): Observed | null {
    const found = this.#inventory.named(kind, name);
    return found?.ref === this.#change.ref ? this.#seen : found;
  }
  /**
   * The provider returns no digest of the code of a version. So for the uploaded one this says what was sent, once the
   * provider lists it. That it runs the right code is shown by its answer on `/health`, and by nothing before that.
   */
  versions(ref: string): readonly Version[] {
    const known = this.#inventory.versions(ref);
    if (ref !== this.#change.ref || this.#uploaded === null || !this.#versions.has(this.#uploaded) || known.some((item) => item.version === this.#uploaded)) return known;
    const { bundleDigest, configDigest, lifecycleDigest, bindings, databases } = this.#change.desired as unknown as Version;
    return [{ version: this.#uploaded, bundleDigest, configDigest, lifecycleDigest, bindings, databases, secretRevision: known[0]?.secretRevision ?? 1 }, ...known];
  }
  /** The provider's list does not say which upload made a version. So a lost answer to an upload stays open. */
  uploaded(): null {
    return null;
  }
  madeByUs(): boolean {
    return false;
  }
  health(): Promise<unknown> {
    return Promise.reject(new NotAsked("the host asks the version between two calls"));
  }

  async send({ step, version }: Command): Promise<Answered> {
    const target = this.#target;
    const observedDigest = this.#state;
    let operation: string;
    let body: Json;
    const newest = [...this.#versions.keys()][0]!;
    if (step.kind === "apply") {
      operation = this.#family!.sends;
      body = this.#family!.body(this.#change.desired as JsonObject);
    } else if (step.kind === "upload") {
      const active = (this.#seen!.state as unknown as { active: readonly Serving[] }).active;
      // Bindings and secrets are taken over from the newest upload. That is only right while they are those of the version
      // in use. After a rollback the newest upload is the version that was given up, which had taken them from there.
      if (active.length !== 1 || this.#origins.of(active[0]!.version) !== this.#origins.of(newest)) throw new Rejected("a newer upload exists", "source_changed", true);
      operation = "workers.versions.create";
      body = this.#upload;
    } else {
      operation = "workers.deployments.create";
      const share = step.kind === "rollback" ? 100 : step.percent;
      const next = step.kind === "rollback" ? (this.#change.desired as { version: string }).version : version!;
      const others = (this.#seen!.state as unknown as { active: readonly Serving[] }).active.filter((item) => item.version !== next);
      const native = (ref: string): string => {
        const id = this.#versions.get(ref);
        if (id === undefined) throw new Rejected("the provider does not list this version", "version_not_listed", true);
        return id;
      };
      body = deploymentBody([{ version: native(next), percent: share }, ...(share === 100 ? [] : [{ version: native(others[0]!.version), percent: 100 - share }])]);
    }
    this.sent.add(operation);
    let value: Json;
    try {
      ({ value } = await this.#scope.gateway.mutate(operation, {
        target, observedDigest, body, ...(step.kind === "upload" ? { query: { bindings_inherit: "strict" } } : {}),
      }));
    } catch (error) {
      // Every other reason of the gateway means that nothing was sent, or that the provider refused it as a whole.
      if (error instanceof ConnectorError && error.reason !== "mutation_outcome_unknown") throw new Rejected("refused", error.reason, true);
      throw error;
    }
    const facts = { operation, observed: observedDigest, body: bodyDigest(body) };
    if (step.kind !== "upload") return { version: null, facts };
    this.#uploaded = versionRef(target, String(field(value, "id", "string")));
    this.#origins.note(this.#uploaded, newest);
    return { version: this.#uploaded, facts };
  }
}
