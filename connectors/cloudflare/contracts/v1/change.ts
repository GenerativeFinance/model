/**
 * The one description of a change that the policy (B), the inventory (C), the release engine (D), the tools (F) and the
 * connector share. `architecture/change-contract.md` explains it.
 *
 * The two plan formats are session B's (`policy/documents.ts`), and sessions B and D both use them. This file does not add
 * a third. Whether the steps of a plan make sense together is the policy's question (`checkSteps`), not asked here.
 */
import { z } from "zod";
import { digest, sha256 } from "./canonical.ts";
import type { Json } from "./canonical.ts";
import type { HostContext, ResourceBinding } from "./context.ts";
import { ConnectorError } from "./errors.ts";
import type { ProviderFault } from "./ports.ts";
import { Count, Digest, Environment, Timestamp } from "./primitives.ts";
import type { Kind, ToolCall } from "./tools.ts";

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
/** Stands for the version that step `n` of the same plan uploads. It has no identifier yet when the plan is approved. */
export const plannedVersion = (step: number): string => `$step:${step}`;

export interface Serving {
  /** `versionRefOf` or `plannedVersion`. */
  readonly version: string;
  readonly percent: number;
}
/** The state that a deployment replaces: which versions serve, and how much. */
export const servingDigest = (worker: string, serving: readonly Serving[]): string =>
  digest({ worker, active: serving.map(({ version, percent }) => ({ version, percent })).sort((a, b) => (a.version < b.version ? -1 : 1)) });
/** The body of `workers.deployments.create`. In a plan it has the names above in place of the provider's identifiers. */
export const deploymentBody = (serving: readonly Serving[]): Json =>
  ({ strategy: "percentage", versions: serving.map(({ version, percent }) => ({ version_id: version, percentage: percent })) });
/** `PendingChange.bodyDigest` and `body_digest` of a step. It covers the bytes, and with them the order of the keys. */
export const bodyDigestOf = (body: Json): string => sha256(JSON.stringify(body));

// Plans ---------------------------------------------------------------------------------------------------------------

const Name = z.string().regex(/^[a-z][a-z0-9-]{0,62}$/);
const Handle = z.string().regex(/^ref_[0-9a-f]{40}$/);
const Cost = Count.max(1_000_000_000);
const planFields = {
  project: Name,
  environment: Environment,
  profile_digest: Digest,
  operation: z.string().max(40).regex(/^[a-z_]+$/).describe("The policy's verb, such as `deploy`."),
  kind: z.string().max(40).regex(/^[a-z0-9_]+$/).describe("Short name of the policy, such as `d1`."),
  ref: Handle,
  resource_key: Digest,
  base_state_digest: Digest,
  desired_state_digest: Digest,
  artifact_digest: Digest.nullable(),
  max_cost_microusd: Cost,
  created_at: Timestamp,
  expires_at: Timestamp,
};
export const ChangePlan = z.strictObject({ contract: z.literal("gefi.cloudflare.plan.v1"), ...planFields });
export type ChangePlan = z.infer<typeof ChangePlan>;

export const PlanStep = z.strictObject({
  operation: z.string().max(80).regex(/^[a-z0-9_]+(?:\.[a-z0-9_]+)+$/).describe("A registered provider operation."),
  state_digest: Digest.describe("The one state in which this step may start."),
  body_digest: Digest.nullable().describe("Digest of the body, with handles in place of provider identifiers. Null without a body."),
  traffic: z
    .array(z.strictObject({ version: z.string().regex(/^(?:ref_[0-9a-f]{40}|\$step:\d)$/), percent: z.number().int().min(0).max(100) })).min(1).max(2)
    .nullable().describe("For a deployment: which versions serve afterwards, and how much."),
  max_cost_microusd: Cost,
});
export type PlanStep = z.infer<typeof PlanStep>;
/** One resource and every provider request that changes it, in order. */
export const StepPlan = z.strictObject({
  contract: z.literal("gefi.cloudflare.plan.v2"),
  ...planFields,
  version_ref: Handle.nullable().describe("For a rollback: the version that serves everything in the end."),
  recovers: Digest.nullable().describe("The stopped release that this one repairs."),
  release: z.strictObject({
    digest: Digest, position: z.number().int().min(0).max(15), resource_keys: z.array(Digest).min(1).max(16), depends_on: z.array(z.number().int().min(0).max(14)).max(15),
  }),
  steps: z.array(PlanStep).min(1).max(16),
});
export type StepPlan = z.infer<typeof StepPlan>;

const PLAN_NAME = /^gefi\.cloudflare\.plan\./;
/**
 * A plan with steps, or null for a plan that has none. A document that carries the name of this family and is not one of
 * its two versions is refused.
 */
export function stepPlanOf(plan: Json): StepPlan | null {
  const name = typeof plan === "object" && plan !== null && !Array.isArray(plan) ? (plan as Readonly<Record<string, Json>>)["contract"] : null;
  if (typeof name !== "string" || !PLAN_NAME.test(name)) return null;
  if (name === "gefi.cloudflare.plan.v1") {
    if (!ChangePlan.safeParse(plan).success) throw new ConnectorError("plan_changed");
    return null;
  }
  const parsed = StepPlan.safeParse(plan);
  if (!parsed.success) throw new ConnectorError(name === "gefi.cloudflare.plan.v2" ? "plan_changed" : "unsupported_version");
  return parsed.data;
}

/** Whether a call may use this plan at all. Policy asks more, and asks it independently. */
export function checkCall(plan: StepPlan, call: ToolCall, context: HostContext, target: ResourceBinding | undefined, now: number): void {
  const releases = plan.operation === "deploy" || plan.operation === "rollback";
  if (releases && call.tool === "cf_apply") throw new ConnectorError("unsupported_operation");
  if (call.tool !== (releases ? `cf_${plan.operation}` : "cf_apply")) throw new ConnectorError("plan_changed");
  if (plan.project !== context.project || plan.environment !== call.input.env) throw new ConnectorError("profile_mismatch");
  if (!target || target.env !== plan.environment || resourceKeyOf(target) !== plan.resource_key) throw new ConnectorError("resource_not_assigned");
  if (now < Date.parse(plan.created_at) || now >= Date.parse(plan.expires_at)) throw new ConnectorError("plan_changed");
  if (call.tool === "cf_deploy" && call.input.bundleDigest !== plan.artifact_digest) throw new ConnectorError("approval_mismatch");
  if (call.tool === "cf_rollback" && call.input.versionRef !== plan.version_ref) throw new ConnectorError("approval_mismatch");
}

/**
 * The place in the plan of a change that is about to be sent. Everything that is no step of the plan is refused. The
 * version that the plan uploads can be called by its place in the plan or by its own handle, as in session B's policy.
 */
export function stepOf(plan: StepPlan, target: ResourceBinding, change: { readonly operationId: string; readonly observedDigest: string; readonly body: Json | undefined }): number {
  const { operationId, observedDigest, body } = change;
  if (target.ref !== plan.ref) throw new ConnectorError("resource_not_assigned");
  const candidates = plan.steps.flatMap((step, index) => (step.operation === operationId ? [{ step, index }] : []));
  if (candidates.length === 0) throw new ConnectorError("unsupported_operation");
  const sent = versionsIn(body, target);
  const found = candidates.find(({ step, index }) => {
    if (step.state_digest === observedDigest) return true;
    const before = plan.steps[index - 1]?.traffic;
    const own = step.traffic === null ? null : uploadedIn(sent, step.traffic);
    return before != null && own !== null && servingDigest(target.nativeId, before.map((each) => ({ ...each, version: isPlanned(each.version) ? own : each.version }))) === observedDigest;
  });
  if (!found) throw new ConnectorError("source_changed");
  const { traffic, body_digest } = found.step;
  if ((body === undefined ? null : bodyDigestOf(traffic === null ? body : inPlanTerms(body, traffic, target))) !== body_digest) throw new ConnectorError("approval_mismatch");
  return found.index;
}
const isPlanned = (version: string): boolean => version.startsWith("$");
const recordOf = (value: Json | undefined): Readonly<Record<string, Json>> =>
  typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Readonly<Record<string, Json>>) : {};
/** Handles of the versions in a deployment body. */
function versionsIn(body: Json | undefined, target: ResourceBinding): readonly string[] {
  const { versions } = recordOf(body);
  return (Array.isArray(versions) ? versions : []).map((each: Json) => {
    const id = recordOf(each)["version_id"];
    return typeof id === "string" && /^[0-9a-f-]{36}$/.test(id) ? versionRefOf(target, id) : "";
  });
}
/** The one version in the body that the step does not name, which must then be the uploaded one. */
function uploadedIn(sent: readonly string[], traffic: readonly Serving[]): string | null {
  const others = sent.filter((ref) => !traffic.some((each) => each.version === ref));
  return others.length === 1 && others[0] !== "" && traffic.some((each) => isPlanned(each.version)) ? others[0]! : null;
}
function inPlanTerms(body: Json, traffic: readonly Serving[], target: ResourceBinding): Json {
  const sent = versionsIn(body, target);
  const own = uploadedIn(sent, traffic);
  const planned = traffic.find((each) => isPlanned(each.version))?.version;
  const { versions } = recordOf(body);
  if (!Array.isArray(versions)) throw new ConnectorError("approval_mismatch");
  return { ...recordOf(body), versions: versions.map((each: Json, index) => ({ ...recordOf(each), version_id: sent[index] === own ? planned! : sent[index]! })) };
}

// Evidence ------------------------------------------------------------------------------------------------------------

/** What the connector itself saw of each change. It goes into the journal's outcome record, whatever the handler says. */
export interface SentChange {
  readonly operation: string;
  /** Place in the plan, or null for a plan without steps. */
  readonly step: number | null;
  readonly stateDigest: string;
  readonly bodyDigest: string | null;
  /** `refused`: the provider certainly did nothing. `unknown`: it may have. */
  readonly outcome: "accepted" | "refused" | "unknown";
  readonly provider: ProviderFault | null;
}
