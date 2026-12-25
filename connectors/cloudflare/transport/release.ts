/**
 * Runs the steps of a `gefi.cloudflare.plan.v2`, and nothing else. Before each change it reads which versions serve,
 * compares that with the one state in which the step may start, rebuilds the request, and compares its digest with the
 * approved one. Policy is then asked about the same facts.
 */
import {
  deploymentDigest, digestsMatch, plannedVersion, requestDigestOf, resourceKeyOf, servingAfter, servingDigest, UPLOAD_QUERY, versionRefOf,
} from "../contracts/v1/change.ts";
import type { RecoveryEvidence, ReleasePlan, ReleaseStep, Serving, StepReceipt } from "../contracts/v1/change.ts";
import { digest } from "../contracts/v1/canonical.ts";
import type { Json } from "../contracts/v1/canonical.ts";
import type { HostContext, ResourceBinding } from "../contracts/v1/context.ts";
import { ConnectorError } from "../contracts/v1/errors.ts";
import type { Clock, HealthPort, Integration, ReleasePort } from "../contracts/v1/ports.ts";
import { timestamp } from "./clock.ts";
import type { Deadline } from "./clock.ts";
import type { Gateway } from "./gateway.ts";

const VERSION_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const changed = () => new ConnectorError("provider_schema_changed");
const record = (value: Json | undefined): Readonly<Record<string, Json>> => {
  if (typeof value !== "object" || value === null || Array.isArray(value)) throw changed();
  return value as Readonly<Record<string, Json>>;
};
const versionId = (value: Json | undefined): string => {
  if (typeof value !== "string" || !VERSION_ID.test(value)) throw changed();
  return value;
};
/** The entry with the highest rank. It must also come first, as Cloudflare documents, or the page is not what it seems. */
function newest(value: Json, key: string, rank: (item: Readonly<Record<string, Json>>) => unknown): Readonly<Record<string, Json>> {
  const list = record(value)[key];
  if (!Array.isArray(list) || list.length === 0) throw changed();
  const items = list.map(record);
  const ranks = items.map(rank);
  if (ranks.some((each) => typeof each !== "number" || !Number.isFinite(each))) throw changed();
  if (ranks.slice(1).some((each) => (each as number) >= (ranks[0] as number))) throw new ConnectorError("coverage_incomplete");
  return items[0]!;
}

export interface ReleaseOptions {
  readonly plan: ReleasePlan;
  readonly planDigest: string;
  readonly approvalRef: string;
  readonly target: ResourceBinding;
  readonly context: HostContext;
  readonly gateway: Gateway;
  readonly health: HealthPort | undefined;
  readonly integration: Integration;
  readonly deadline: Deadline;
  readonly clock: Clock;
}

/** Everything that must hold before a release may start at all. */
export function checkRelease(
  plan: ReleasePlan,
  { context, target, bundleDigest, now, health }: {
    readonly context: HostContext; readonly target: ResourceBinding | undefined; readonly bundleDigest: string; readonly now: number; readonly health: HealthPort | undefined;
  },
): ResourceBinding {
  if (!target || target.kind !== "worker" || plan.resource_key !== resourceKeyOf(target)) throw new ConnectorError("resource_not_assigned");
  if (plan.project !== context.project || plan.environment !== target.env) throw new ConnectorError("profile_mismatch");
  if (plan.artifact_digest !== bundleDigest) throw new ConnectorError("approval_mismatch");
  if (now < Date.parse(plan.created_at) || now >= Date.parse(plan.expires_at)) throw new ConnectorError("plan_changed");
  if (!digestsMatch(plan, target.nativeId)) throw new ConnectorError("plan_changed");
  if (!health) throw new ConnectorError("dependency_missing");
  return target;
}

export class ReleaseRunner implements ReleasePort {
  readonly #o: ReleaseOptions;
  readonly #receipts: StepReceipt[] = [];
  #index = 0;
  #busy = false;
  #uploaded: string | null = null;
  #baseId: string | null = null;
  /** The state after the last deployment that was sent. */
  #reached: string | null = null;
  #outcome: RecoveryEvidence["outcome"] = "not_changed";
  #undoing = false;

  constructor(options: ReleaseOptions) {
    this.#o = options;
  }

  get plan(): ReleasePlan {
    return this.#o.plan;
  }
  get next(): string | null {
    return this.plan.steps[this.#index]?.id ?? null;
  }
  get evidence(): RecoveryEvidence {
    // The call can end, for example by its deadline, while a request is still out.
    const open = this.#busy && this.#o.gateway.mayHaveChanged;
    const { planDigest, approvalRef, integration, target } = this.#o;
    return {
      contract: "gefi.cloudflare.recovery-evidence.v1", integration, plan_digest: planDigest, approval_ref: approvalRef, base_version: this.plan.base_version,
      uploaded_version: this.#uploaded && versionRefOf(target, this.#uploaded), outcome: open ? "unknown" : this.#outcome, receipts: [...this.#receipts], data_restored: false,
    };
  }
  /** What an answer has to admit. Empty only for a release that ran to its end and was found healthy. */
  get gaps(): readonly string[] {
    return this.#outcome === "released" ? [] : [this.#outcome === "rolled_back" ? "rolled_back" : "release_incomplete"];
  }

  async run(stepId: string, upload?: Json): Promise<StepReceipt> {
    const step = this.plan.steps[this.#index];
    // Skipping, repeating and overlapping steps are all the same mistake: this step is not the next one.
    if (this.#busy || !step || step.id !== stepId || (upload !== undefined) !== (step.action === "upload_version")) {
      throw new ConnectorError("unsupported_operation");
    }
    this.#busy = true;
    try {
      const receipt = await this.#perform(step, upload);
      this.#receipts.push(receipt);
      if (step.action === "upload_version") this.#outcome = "stopped";
      this.#advance(step, receipt.status === "done");
      return receipt;
    } catch (error) {
      const unknown = error instanceof ConnectorError && error.reason === "mutation_outcome_unknown";
      this.#receipts.push(this.#receipt(step, unknown ? "unknown" : "refused", null, null));
      // Nothing follows an error. After an unclear change nobody knows in which state a rollback would start.
      this.#index = this.plan.steps.length;
      this.#outcome = unknown ? "unknown" : this.#uploaded === null ? "not_changed" : "stopped";
      throw error;
    } finally {
      this.#busy = false;
    }
  }

  #receipt(step: ReleaseStep, status: StepReceipt["status"], observed: string | null, request: string | null): StepReceipt {
    return { step: step.id, action: step.action, status, at: timestamp(this.#o.clock.now()), request_digest: request, observed_state_digest: observed };
  }

  #advance(step: ReleaseStep, good: boolean): void {
    const { steps } = this.plan;
    const rollback = steps.findIndex((each) => each.action === "rollback_version");
    if (!good) {
      // A failed check leads to the approved way back, or to an end. A failed way back always ends.
      this.#outcome = "stopped";
      this.#index = this.#undoing || rollback < 0 ? steps.length : rollback;
      this.#undoing = true;
      return;
    }
    this.#index += 1;
    if (step.action === "deploy_version" || step.action === "rollback_version") this.#outcome = "stopped";
    if (this.#undoing && this.#index === steps.length) this.#outcome = "rolled_back";
    if (!this.#undoing && (this.#index === rollback || this.#index === steps.length)) {
      this.#outcome = "released";
      this.#index = steps.length;
    }
  }

  async #perform(step: ReleaseStep, upload: Json | undefined): Promise<StepReceipt> {
    const { target, context, health, deadline } = this.#o;
    switch (step.action) {
      case "upload_version": {
        const observed = servingDigest(target.nativeId, await this.#serving());
        await this.#newestIsServing();
        const body_digest = digest(upload);
        const value = await this.#change(step, observed, step.expected_state_digest, body_digest, UPLOAD_QUERY, upload!);
        const id = typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Readonly<Record<string, Json>>)["id"] : null;
        // The upload was accepted. An answer that does not name a new version leaves its result open.
        if (typeof id !== "string" || !VERSION_ID.test(id) || id === this.#baseId) throw new ConnectorError("mutation_outcome_unknown");
        this.#uploaded = id;
        return this.#receipt(step, "done", observed, step.request_digest);
      }
      case "deploy_version":
      case "rollback_version": {
        const observed = servingDigest(target.nativeId, await this.#serving());
        const undo = step.action === "rollback_version";
        const expected = undo ? this.#reached! : step.expected_state_digest;
        if (undo && !step.expected_state_digests.includes(expected)) throw new ConnectorError("plan_changed");
        const serving = undo ? [{ version: this.plan.base_version, percent: 100 }] : servingAfter(step.percent, this.plan.artifact_digest, this.plan.base_version);
        const idOf = ({ version }: Serving) => (version === this.plan.base_version ? this.#baseId! : this.#uploaded!);
        const body = { strategy: "percentage", versions: serving.map((each) => ({ version_id: idOf(each), percentage: each.percent })) };
        await this.#change(step, observed, expected, deploymentDigest(serving), {}, body);
        this.#reached = step.result_state_digest;
        return this.#receipt(step, "done", observed, step.request_digest);
      }
      case "readback": {
        const observed = servingDigest(target.nativeId, await this.#serving());
        return this.#receipt(step, observed === step.expected_state_digest ? "done" : "failed", observed, null);
      }
      case "verify_health": {
        let verdict: string;
        try {
          verdict = await deadline.race(
            health!.verify(context, { target, check: step.check, version: versionRefOf(target, this.#uploaded!), artifactDigest: this.plan.artifact_digest }, deadline.signal),
          );
        } catch {
          // A check that cannot answer is no reason to leave the new version in place. A passed deadline ends the next step.
          verdict = "unknown";
        }
        return this.#receipt(step, verdict === "healthy" ? "done" : "failed", null, null);
      }
    }
  }

  #change(
    step: Extract<ReleaseStep, { request_digest: string }>, observed: string, expected: string, bodyDigest: string,
    query: Readonly<Record<string, string>>, body: Json,
  ): Promise<Json> {
    const { gateway, target } = this.#o;
    const request = requestDigestOf({ operation: step.operation, ref: this.plan.ref, query, body_digest: bodyDigest });
    if (bodyDigest !== step.body_digest || request !== step.request_digest) throw new ConnectorError("approval_mismatch");
    if (observed !== expected) throw new ConnectorError("source_changed");
    const binding = { id: step.id, index: this.#index, action: step.action, requestDigest: request, expectedStateDigest: expected };
    return gateway.change(step.operation, { target, observedDigest: observed, query, body }, { step: binding, bodyDigest }).then(({ value }) => value);
  }

  /** Which versions serve now, under their public names. */
  async #serving(): Promise<readonly Serving[]> {
    const { gateway, target } = this.#o;
    const { value } = await gateway.read("workers.deployments.list", { target });
    const versions = newest(value, "deployments", (item) => Date.parse(String(item["created_on"])))["versions"];
    if (!Array.isArray(versions) || versions.length === 0) throw changed();
    return versions.map(record).map((item) => {
      const id = versionId(item["version_id"]);
      const percent = item["percentage"];
      if (typeof percent !== "number") throw changed();
      const ref = versionRefOf(target, id);
      if (ref === this.plan.base_version) this.#baseId = id;
      return { version: id === this.#uploaded ? plannedVersion(this.plan.artifact_digest) : ref, percent };
    });
  }

  /** `inherit` takes bindings from the newest upload. That is only right while the newest upload is the one that serves. */
  async #newestIsServing(): Promise<void> {
    const { gateway, target } = this.#o;
    const { value } = await gateway.read("workers.versions.list", { target });
    const top = versionId(newest(value, "items", (item) => item["number"])["id"]);
    if (versionRefOf(target, top) !== this.plan.base_version) throw new ConnectorError("source_changed");
  }
}
