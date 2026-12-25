/**
 * The one description of a change that the policy (B), the inventory (C), the release engine (D), the tools (F) and the
 * connector share. `architecture/change-contract.md` explains it.
 *
 * `plan.v1` is the document that B's policy signs off: one resource, one operation. `plan.v2` has the same fields and the
 * exact steps of a release. A reader that knows only version 1 refuses version 2 by its name.
 */
import { z } from "zod";
import { digest } from "./canonical.ts";
import type { Json } from "./canonical.ts";
import type { ResourceBinding } from "./context.ts";
import { ConnectorError } from "./errors.ts";
import { ApprovalRef, CheckId, Count, Digest, Environment, Ref, Timestamp, VersionRef } from "./primitives.ts";
import type { Kind } from "./tools.ts";

// Names ---------------------------------------------------------------------------------------------------------------

/** Short names of the policy. Every other kind has the same name everywhere. */
const SHORT = { d1_database: "d1", r2_bucket: "r2", kv_namespace: "kv", zone_ruleset: "ruleset" } as const satisfies Partial<Record<Kind, string>>;
/** Things that plans name although they are part of another resource and have no handle of their own. */
const PARTS = { worker_secret: "worker", queue_consumer: "queue", zone_setting: "zone", api_shield: "zone" } as const satisfies Record<string, Kind>;

export const policyKind = (kind: Kind): string => (Object.hasOwn(SHORT, kind) ? SHORT[kind as keyof typeof SHORT] : kind);
/** The connector's kind for a name that any session uses, and the part of it that is meant. */
export function canonicalKind(name: string, kinds: readonly Kind[]): { readonly kind: Kind; readonly part: string | null } | null {
  if (Object.hasOwn(PARTS, name)) return { kind: PARTS[name as keyof typeof PARTS], part: name };
  const kind = kinds.find((each) => each === name || policyKind(each) === name);
  return kind ? { kind, part: null } : null;
}

type Identity = Pick<ResourceBinding, "accountId" | "zoneId" | "kind" | "nativeId">;
/** One identity per provider resource, the same in every project. Equal to `resourceKey` in `identity/profile.ts`. */
export const resourceKeyOf = ({ accountId, zoneId, kind, nativeId }: Identity): string =>
  digest({ contract: "gefi.cloudflare.resource.v1", account: accountId, zone: zoneId, kind: policyKind(kind), id: nativeId });

type WorkerIdentity = Pick<ResourceBinding, "accountId" | "nativeId">;
/** Public handle of a Worker version. */
export const versionRefOf = ({ accountId, nativeId }: WorkerIdentity, versionId: string): string =>
  `ref_${digest(["version", accountId, nativeId, versionId]).slice(0, 40)}`;
/** Names the version that a plan is going to upload. It has no identifier yet when the plan is approved. */
export const plannedVersion = (artifactDigest: string): string => `artifact:${artifactDigest}`;

export interface Serving {
  /** `versionRefOf` or `plannedVersion`. */
  readonly version: string;
  readonly percent: number;
}
/** The state that a deployment replaces: which versions serve, and how much. */
export const servingDigest = (worker: string, serving: readonly Serving[]): string =>
  digest({
    worker,
    // Cloudflare allows fractions of a percent. The canonical form has integers only.
    active: serving.map(({ version, percent }) => ({ version, percent: Number.isInteger(percent) ? percent : String(percent) }))
      .sort((a, b) => (a.version < b.version ? -1 : 1)),
  });

/** What a person approves about one provider request: everything except credentials and identifiers that do not exist yet. */
export const requestDigestOf = (request: {
  readonly operation: string;
  readonly ref: string;
  readonly query: Readonly<Record<string, string>>;
  readonly body_digest: string | null;
}): string => digest({ contract: "gefi.cloudflare.request-binding.v1", ...request });

/** The deployment body in approved form: with the names above in place of provider identifiers. */
export const deploymentDigest = (serving: readonly Serving[]): string =>
  digest({ strategy: "percentage", versions: serving.map(({ version, percent }) => ({ version, percentage: percent })) });

// Plans ---------------------------------------------------------------------------------------------------------------

const planFields = {
  project: z.string().min(1).max(96),
  environment: Environment,
  profile_digest: Digest,
  operation: z.string().max(40).regex(/^[a-z_]+$/),
  kind: z.string().max(40).regex(/^[a-z0-9_]+$/).describe("Short name of the policy, such as `d1`."),
  ref: Ref,
  resource_key: Digest,
  base_state_digest: Digest,
  desired_state_digest: Digest,
  artifact_digest: Digest.nullable(),
  max_cost_microusd: Count.max(1_000_000_000),
  created_at: Timestamp,
  expires_at: Timestamp,
};
export const ChangePlan = z.strictObject({ contract: z.literal("gefi.cloudflare.plan.v1"), ...planFields });
export type ChangePlan = z.infer<typeof ChangePlan>;

const StepId = z.string().max(40).regex(/^[a-z][a-z0-9_]*$/);
const Percent = z.number().int().min(1).max(100);
const step = <A extends string, F extends z.ZodRawShape>(action: A, fields: F) => z.strictObject({ id: StepId, action: z.literal(action), ...fields });
const bound = { request_digest: Digest, body_digest: Digest, expected_state_digest: Digest };
export const ReleaseStep = z.discriminatedUnion("action", [
  step("upload_version", { operation: z.literal("workers.versions.create"), ...bound }),
  step("deploy_version", { operation: z.literal("workers.deployments.create"), percent: Percent, ...bound, result_state_digest: Digest }),
  step("readback", { expected_state_digest: Digest }),
  step("verify_health", { check: CheckId }),
  step("rollback_version", {
    operation: z.literal("workers.deployments.create"),
    request_digest: Digest,
    body_digest: Digest,
    expected_state_digests: z.array(Digest).min(1).max(6).describe("Results of the deployments that it may undo, in their order."),
    result_state_digest: Digest,
    compatibility_digest: Digest.describe("Evidence that the earlier version still fits its bindings, data and Durable Object classes."),
  }),
]);
export type ReleaseStep = z.infer<typeof ReleaseStep>;
export type StepAction = ReleaseStep["action"];

const ORDER = /^upload_version(?: deploy_version readback verify_health){1,6}(?: rollback_version readback)?$/;
/** The states must follow from each other, so that no step can start from a state that nobody approved. */
function chained(plan: { base_state_digest: string; desired_state_digest: string; steps: readonly ReleaseStep[] }): boolean {
  const { steps } = plan;
  if (new Set(steps.map((each) => each.id)).size !== steps.length || !ORDER.test(steps.map((each) => each.action).join(" "))) return false;
  let state = plan.base_state_digest;
  const reached: string[] = [];
  for (const each of steps) {
    if (each.action === "verify_health") continue;
    if (each.action === "rollback_version") {
      if (plan.desired_state_digest !== state || each.expected_state_digests.join() !== reached.join() || each.result_state_digest !== plan.base_state_digest) return false;
      state = each.result_state_digest;
      continue;
    }
    if (each.expected_state_digest !== state) return false;
    if (each.action === "deploy_version") reached.push((state = each.result_state_digest));
  }
  return reached.at(-1) === plan.desired_state_digest && new Set([plan.base_state_digest, ...reached]).size === reached.length + 1;
}

export const ReleasePlan = z
  .strictObject({
    contract: z.literal("gefi.cloudflare.plan.v2"),
    ...planFields,
    // Every release beyond development needs a decision that has not been made.
    environment: z.literal("dev"),
    operation: z.literal("deploy"),
    kind: z.literal("worker"),
    artifact_digest: Digest,
    base_version: VersionRef.describe("The version that serves all traffic now, and to which a rollback returns."),
    steps: z.array(ReleaseStep).min(4).max(21),
  })
  .refine(chained, "the steps do not follow from each other");
export type ReleasePlan = z.infer<typeof ReleasePlan>;

const PLAN_NAME = /^gefi\.cloudflare\.plan\./;
/**
 * A plan with steps, or null for a plan that has none. A document that carries the name of this family and is not one of
 * its two versions is refused.
 */
export function releasePlanOf(plan: Json): ReleasePlan | null {
  const name = typeof plan === "object" && plan !== null && !Array.isArray(plan) ? (plan as Readonly<Record<string, Json>>)["contract"] : null;
  if (typeof name !== "string" || !PLAN_NAME.test(name)) return null;
  if (name === "gefi.cloudflare.plan.v1") {
    if (!ChangePlan.safeParse(plan).success) throw new ConnectorError("plan_changed");
    return null;
  }
  const parsed = ReleasePlan.safeParse(plan);
  if (!parsed.success) throw new ConnectorError(name === "gefi.cloudflare.plan.v2" ? "plan_changed" : "unsupported_version");
  return parsed.data;
}

/** The upload always asks Cloudflare to refuse a binding that it cannot take over. */
export const UPLOAD_QUERY: Readonly<Record<string, string>> = Object.freeze({ bindings_inherit: "strict" });

export interface ReleaseInput {
  readonly project: string;
  readonly profileDigest: string;
  readonly target: Pick<ResourceBinding, "ref" | "kind" | "accountId" | "zoneId" | "nativeId">;
  /** `versionRefOf` the version that serves all traffic now. */
  readonly baseVersion: string;
  readonly artifactDigest: string;
  /** The body of `workers.versions.create`: `{ metadata, files }`. */
  readonly upload: Json;
  /** Share of the new version after each deployment. The last one is 100. */
  readonly percents: readonly number[];
  readonly check: string;
  /** Null when there is no proof that the earlier version still fits. Then a failed release stops where it is. */
  readonly compatibilityDigest: string | null;
  readonly maxCostMicrousd: number;
  readonly createdAt: string;
  readonly expiresAt: string;
}
/** Work out every digest of a release. Pure, so that a reviewer can repeat it. */
export function buildReleasePlan(input: ReleaseInput): ReleasePlan {
  const { target, baseVersion, artifactDigest, percents } = input;
  const { ref } = target;
  const worker = target.nativeId;
  const base: Serving = { version: baseVersion, percent: 100 };
  const deployment = (serving: readonly Serving[]) => ({ operation: "workers.deployments.create" as const, ...deploymentBinding(ref, worker, serving) });
  const base_state_digest = servingDigest(worker, [base]);
  const body_digest = digest(input.upload);
  const steps: ReleaseStep[] = [{
    id: "upload", action: "upload_version", operation: "workers.versions.create", body_digest, expected_state_digest: base_state_digest,
    request_digest: requestDigestOf({ operation: "workers.versions.create", ref, query: UPLOAD_QUERY, body_digest }),
  }];
  const reached: string[] = [];
  percents.forEach((percent, index) => {
    const sent = deployment(servingAfter(percent, artifactDigest, baseVersion));
    steps.push(
      { id: `deploy_${index + 1}`, action: "deploy_version", percent, expected_state_digest: reached.at(-1) ?? base_state_digest, ...sent },
      { id: `readback_${index + 1}`, action: "readback", expected_state_digest: sent.result_state_digest },
      { id: `health_${index + 1}`, action: "verify_health", check: input.check },
    );
    reached.push(sent.result_state_digest);
  });
  if (input.compatibilityDigest !== null) {
    steps.push(
      { id: "rollback", action: "rollback_version", ...deployment([base]), expected_state_digests: reached, compatibility_digest: input.compatibilityDigest },
      { id: "rollback_readback", action: "readback", expected_state_digest: base_state_digest },
    );
  }
  if (percents.at(-1) !== 100 || target.kind !== "worker") throw new TypeError("a release moves all traffic of one Worker");
  return ReleasePlan.parse({
    contract: "gefi.cloudflare.plan.v2", project: input.project, environment: "dev", profile_digest: input.profileDigest, operation: "deploy",
    kind: "worker", ref, resource_key: resourceKeyOf(target), base_state_digest, desired_state_digest: reached.at(-1), artifact_digest: artifactDigest,
    max_cost_microusd: input.maxCostMicrousd, created_at: input.createdAt, expires_at: input.expiresAt, base_version: baseVersion, steps,
  });
}
function deploymentBinding(ref: string, worker: string, serving: readonly Serving[]) {
  const body_digest = deploymentDigest(serving);
  return {
    body_digest, request_digest: requestDigestOf({ operation: "workers.deployments.create", ref, query: {}, body_digest }),
    result_state_digest: servingDigest(worker, serving),
  };
}
/** Whether the shares and versions that a reviewer reads in a plan are those that its digests stand for. */
export function digestsMatch(plan: ReleasePlan, worker: string): boolean {
  const base: Serving = { version: plan.base_version, percent: 100 };
  return plan.base_state_digest === servingDigest(worker, [base]) && plan.steps.every((each) => {
    if (each.action !== "deploy_version" && each.action !== "rollback_version") return true;
    const serving = each.action === "rollback_version" ? [base] : servingAfter(each.percent, plan.artifact_digest, plan.base_version);
    const expected = deploymentBinding(plan.ref, worker, serving);
    return each.body_digest === expected.body_digest && each.request_digest === expected.request_digest && each.result_state_digest === expected.result_state_digest;
  });
}
/** The split of traffic that a deployment step asks for. */
export const servingAfter = (percent: number, artifactDigest: string, baseVersion: string): readonly Serving[] => [
  { version: plannedVersion(artifactDigest), percent },
  ...(percent < 100 ? [{ version: baseVersion, percent: 100 - percent }] : []),
];

// Evidence ------------------------------------------------------------------------------------------------------------

export const StepReceipt = z.strictObject({
  step: StepId,
  action: z.enum(["upload_version", "deploy_version", "readback", "verify_health", "rollback_version"]) satisfies z.ZodType<StepAction>,
  /** `refused`: the provider or policy certainly did nothing. `unknown`: it may have. */
  status: z.enum(["done", "failed", "refused", "unknown"]),
  at: Timestamp,
  request_digest: Digest.nullable(),
  /** State found before a change, or by a readback. */
  observed_state_digest: Digest.nullable(),
});
export type StepReceipt = z.infer<typeof StepReceipt>;

export const RecoveryEvidence = z.strictObject({
  contract: z.literal("gefi.cloudflare.recovery-evidence.v1"),
  integration: z.enum(["mock", "live"]).describe("Evidence from a mock never qualifies anything."),
  plan_digest: Digest,
  approval_ref: ApprovalRef,
  base_version: VersionRef,
  uploaded_version: VersionRef.nullable(),
  /** `stopped`: a person has to look, because no approved way back was left or its result is unclear. */
  outcome: z.enum(["not_changed", "released", "rolled_back", "stopped", "unknown"]),
  receipts: z.array(StepReceipt).max(21),
  data_restored: z.literal(false).describe("Going back to an earlier version never brings data back."),
});
export type RecoveryEvidence = z.infer<typeof RecoveryEvidence>;
