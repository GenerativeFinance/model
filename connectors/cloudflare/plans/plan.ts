// Compiles one request into one canonical plan. Pure: it reads the inventory it is given and changes nothing.
import { capabilityFor, classify, highest, lookup } from "./catalogue.ts";
import type { Capability, Environment, Recovery, Risk } from "./catalogue.ts";
import { alias, byCodePoint, closed, digest, integer, list, literal, orNull, redactedDiff, REF, ref, Refusal, refuseSecrets, sealed, sha, text, time } from "./core.ts";
import type { Check, DiffLine, Json } from "./core.ts";

export const PLAN_CONTRACT = "gefi.cloudflare.change-plan.d1";
const MANAGER = /^(?:connector|terraform|pulumi|wrangler):[a-z0-9-]{1,63}$/;

/** What the inventory (session C) reports about one resource. `identity` is a digest of the provider's own ID. */
export interface Observed {
  readonly ref: string;
  readonly kind: string;
  readonly project: string;
  readonly environment: Environment;
  readonly manager: string;
  readonly region: string | null;
  readonly identity: string;
  readonly revision: number;
  readonly state: Json;
  readonly dependents: readonly string[];
}

/** One uploaded Worker version, newest first in a list. */
export interface Version {
  readonly version: string;
  readonly bundleDigest: string;
  readonly configDigest: string;
  readonly lifecycleDigest: string | null;
  readonly bindings: readonly { readonly name: string; readonly type: string; readonly target: string }[];
  readonly databases: readonly { readonly ref: string; readonly position: number; readonly journalDigest: string }[];
  /** Moves with every secret change, because the provider makes a new version for one. */
  readonly secretRevision: number;
  /** Set when the running version answered as another release than the one uploaded. What it holds is then only a claim. */
  readonly contradicted?: true;
}

export interface Inventory {
  observe(ref: string): Observed | null;
  /** By the provider's own unique name, whoever owns it. */
  named(kind: string, name: string): Observed | null;
  /** Newest upload first. */
  versions(ref: string): readonly Version[];
}

export interface RestoreProof {
  readonly database: string;
  readonly position: number;
  readonly backupDigest: string;
  readonly restoredDigest: string;
  readonly testedAt: string;
  readonly testedBy: string;
}
export interface RetentionProof {
  readonly target: string;
  readonly holdUntil: string | null;
  readonly clearedBy: string;
  readonly clearedAt: string;
}

export interface ChangeRequest {
  readonly ref: string;
  readonly kind: string;
  readonly action: string;
  /** Digest of the state the author looked at. Null only when nothing exists yet. */
  readonly baseDigest: string | null;
  readonly desired: Json;
  readonly region: string | null;
  readonly dependsOn: readonly string[];
  readonly estimate: { readonly microusd: number; readonly source: string } | null;
  readonly restore: RestoreProof | null;
  readonly retention: RetentionProof | null;
}

export interface PlanRequest {
  readonly project: string;
  readonly environment: Environment;
  readonly account: string;
  readonly actor: string;
  readonly manager: string;
  readonly source: { readonly kind: "manual" | "terraform" | "pulumi" | "wrangler"; readonly digest: string | null };
  readonly artifactDigest: string | null;
  readonly costCeilingMicrousd: number;
  readonly dataRecoveryPlan: string | null;
  readonly createdAt: string;
  readonly expiresAt: string;
  readonly changes: readonly ChangeRequest[];
}

export interface BindingPrecondition {
  readonly kind: string;
  readonly name: string;
  readonly expected: { readonly ref: string; readonly digest: string; readonly revision: number } | null;
}

export interface PlannedChange {
  readonly ref: string;
  readonly kind: string;
  readonly action: string;
  readonly operation: string;
  readonly region: string | null;
  readonly dependsOn: readonly string[];
  /** Captured in new Worker plans. Earlier plans carry only their explicit dependencies. */
  readonly bindingPreconditions?: readonly BindingPrecondition[];
  readonly rollbackVersionDigest?: string;
  readonly owner: string | null;
  readonly expected: { readonly identity: string; readonly revision: number; readonly state: Json; readonly digest: string } | null;
  readonly desired: Json;
  readonly desiredDigest: string;
  readonly diff: readonly DiffLine[];
  readonly capability: Capability;
  readonly risk: Risk;
  readonly reasons: readonly string[];
  readonly estimate: ChangeRequest["estimate"];
  readonly restore: RestoreProof | null;
  readonly retention: RetentionProof | null;
  readonly recovery: { readonly strategy: Recovery; readonly beforeDigest: string | null };
}

export interface ChangePlan {
  readonly contract: typeof PLAN_CONTRACT;
  readonly project: string;
  readonly environment: Environment;
  readonly account: string;
  readonly actor: string;
  readonly manager: string;
  readonly source: PlanRequest["source"];
  readonly artifactDigest: string | null;
  readonly changes: readonly PlannedChange[];
  readonly affected: readonly string[];
  readonly risk: Risk;
  readonly approval: { readonly capability: Capability; readonly independent: true };
  readonly cost: { readonly estimatedMicrousd: number | null; readonly ceilingMicrousd: number };
  readonly recovery: { readonly dataRecoveryPlan: string | null; readonly codeRollbackRestoresData: false };
  readonly createdAt: string;
  readonly expiresAt: string;
  readonly planDigest: string;
}

const money = integer(0, 1_000_000_000_000);
const anything: Check = () => undefined;
const REQUEST = closed({
  project: alias, environment: literal("dev", "staging", "prod"), account: alias, actor: alias, manager: text(MANAGER),
  source: closed({ kind: literal("manual", "terraform", "pulumi", "wrangler"), digest: orNull(sha) }),
  artifactDigest: orNull(sha), costCeilingMicrousd: money, dataRecoveryPlan: orNull(sha), createdAt: time, expiresAt: time,
  changes: list(closed({
    ref, kind: text(/^[a-z0-9_]{1,40}$/), action: text(/^[a-zA-Z]{1,40}$/), baseDigest: orNull(sha), desired: anything,
    region: orNull(literal("eu", "us", "auto")), dependsOn: list(ref, 50),
    estimate: orNull(closed({ microusd: money, source: alias })),
    restore: orNull(closed({ database: ref, position: integer(0, 9999), backupDigest: sha, restoredDigest: sha, testedAt: time, testedBy: alias })),
    retention: orNull(closed({ target: ref, holdUntil: orNull(time), clearedBy: alias, clearedAt: time })),
  }), 50, 1),
});

const CREATES = new Set(["create"]);

/** Digest of everything that must still hold when the change is sent: who owns it, which object it is and its state. */
export function stateDigest(seen: Observed): string {
  return digest({ identity: seen.identity, manager: seen.manager, project: seen.project, environment: seen.environment, region: seen.region, state: seen.state });
}

export function compilePlan(input: unknown, inventory: Inventory): ChangePlan {
  REQUEST(input, "request");
  refuseSecrets(input);
  const request = sealed(input as PlanRequest);
  if (request.expiresAt <= request.createdAt) throw new Refusal("invalid", "the plan expires before it is made");
  if (new Set(request.changes.map(({ ref }) => ref)).size !== request.changes.length) throw new Refusal("duplicate_target", "one plan changes a resource at most once");
  const changes = inOrder(request.changes.map((change) => compileChange(change, request, inventory)));
  if (changes.length > 1) {
    // One deletion, one migration or one lifecycle change at a time, so that each has its own approval and its own readback.
    for (const change of changes) {
      if (change.capability === "X") throw new Refusal("bulk_retire_refused", "a plan removes exactly one resource and does nothing else");
      if (change.action === "migrate") throw new Refusal("migration_not_alone", "a migration needs a plan of its own");
      if (change.reasons.includes("durable_object_lifecycle")) throw new Refusal("lifecycle_not_alone", "a Durable Object lifecycle change needs a plan of its own");
    }
  }
  const affected = [...new Set(changes.flatMap((change) => [change.ref, ...(inventory.observe(change.ref)?.dependents ?? [])]))].sort(byCodePoint);
  const amounts = changes.map((change) => change.estimate?.microusd ?? null);
  const rank: Record<Capability, number> = { D: 0, H: 1, X: 2 };
  const body = {
    contract: PLAN_CONTRACT,
    project: request.project, environment: request.environment, account: request.account, actor: request.actor,
    manager: request.manager, source: request.source, artifactDigest: request.artifactDigest,
    changes, affected,
    risk: highest(changes.map((change) => change.risk)),
    approval: { capability: changes.map((change) => change.capability).reduce((a, b) => (rank[a] >= rank[b] ? a : b)), independent: true as const },
    cost: {
      estimatedMicrousd: amounts.includes(null) ? null : amounts.reduce<number>((sum, value) => sum + (value ?? 0), 0),
      ceilingMicrousd: request.costCeilingMicrousd,
    },
    recovery: { dataRecoveryPlan: request.dataRecoveryPlan, codeRollbackRestoresData: false as const },
    createdAt: request.createdAt, expiresAt: request.expiresAt,
  } as const;
  return sealed({ ...body, planDigest: digest(body) });
}

/** The plan is exactly what its digest says. Everything downstream calls this first. */
export function intact(plan: ChangePlan): ChangePlan {
  const { planDigest, ...body } = plan;
  if (plan.contract !== PLAN_CONTRACT || digest(body) !== planDigest) throw new Refusal("plan_changed", "the plan is not the one its digest names");
  return plan;
}

function compileChange(change: ChangeRequest, request: PlanRequest, inventory: Inventory): PlannedChange {
  const item = lookup(change.kind, change.action);
  item.desired(change.desired, "desired");
  const seen = inventory.observe(change.ref);
  if (CREATES.has(change.action)) {
    if (seen !== null || change.baseDigest !== null) throw new Refusal("already_exists", "a new resource needs a reference that is not in use");
  } else {
    if (seen === null) throw new Refusal(change.action === "retire" ? "already_absent" : "target_missing", "the inventory has no such resource");
    if (seen.kind !== change.kind) throw new Refusal("target_kind_differs", "the reference names another kind of resource");
    if (change.baseDigest !== stateDigest(seen)) throw new Refusal("stale_base", "the resource is not in the state the author looked at");
  }
  const before = seen?.state ?? null;
  if (seen !== null && change.desired !== null && comparableDiff(before, change.desired).length === 0 && ["update", "configure"].includes(change.action)) {
    throw new Refusal("nothing_to_change", "the resource is already in this state");
  }
  const { risk, reasons } = classify(item, request.environment, before, change.desired);
  const grant = capabilityFor(item, request.environment);
  const previous = change.kind === "worker" && change.action === "rollback"
    ? inventory.versions(change.ref).find((version) => version.version === (change.desired as { version: string }).version) : undefined;
  const pinned = captureBindings(change, request, inventory, previous);
  return {
    ref: change.ref, kind: change.kind, action: change.action, operation: item.operation,
    region: change.region ?? seen?.region ?? null, dependsOn: change.dependsOn, owner: seen?.manager ?? null,
    ...(pinned === undefined ? {} : { bindingPreconditions: pinned }),
    ...(previous === undefined ? {} : { rollbackVersionDigest: digest(previous) }),
    expected: seen === null ? null : { identity: seen.identity, revision: seen.revision, state: seen.state, digest: stateDigest(seen) },
    desired: change.desired, desiredDigest: digest(change.desired), diff: comparableDiff(before, change.desired),
    capability: grant === "D" && risk === "critical" ? "H" : grant, risk, reasons, estimate: change.estimate,
    restore: change.restore, retention: change.retention,
    recovery: { strategy: item.recovery, beforeDigest: before === null ? null : digest(before) },
  };
}

function captureBindings(change: ChangeRequest, scope: Pick<PlanRequest, "project" | "environment">, inventory: Inventory, previous: Version | undefined): readonly BindingPrecondition[] | undefined {
  if (change.kind !== "worker") return undefined;
  const bindings = change.action === "deploy"
    ? (change.desired as unknown as { bindings: Version["bindings"] }).bindings
    : previous?.bindings;
  if (bindings === undefined) return undefined;
  const pinned = new Map<string, BindingPrecondition>();
  for (const binding of bindings) {
    if (binding.type === "durable_object") continue;
    const kind = binding.type === "service" ? "worker" : binding.type;
    const name = binding.target;
    const seen = inventory.named(kind, name);
    if (seen?.ref === change.ref) continue;
    const expected = seen !== null && seen.kind === kind && seen.project === scope.project && seen.environment === scope.environment
      ? { ref: seen.ref, digest: stateDigest(seen), revision: seen.revision } : null;
    pinned.set(`${kind}:${name}`, { kind, name, expected });
  }
  return [...pinned.entries()].sort(([a], [b]) => byCodePoint(a, b)).map(([, item]) => item);
}

/** Fields that the change does not mention stay as they are, so the diff leaves them out. */
function comparableDiff(before: Json, desired: Json): DiffLine[] {
  const partial = before !== null && desired !== null && typeof before === "object" && typeof desired === "object";
  return redactedDiff(partial ? Object.fromEntries(Object.entries(before).filter(([key]) => Object.hasOwn(desired, key))) : before, desired);
}

/** References a change makes to other resources in its desired state. They count as dependencies even when nobody listed them. */
function mentioned(desired: Json): string[] {
  if (typeof desired === "string") return REF.test(desired) ? [desired] : [];
  if (Array.isArray(desired)) return desired.flatMap(mentioned);
  return desired !== null && typeof desired === "object" ? Object.values(desired).flatMap(mentioned) : [];
}

/** Dependencies first, then by reference, so the order never depends on how the request was written. */
function inOrder(changes: readonly PlannedChange[]): PlannedChange[] {
  const waiting = new Map(changes.map((change) => [change.ref, change]));
  const needs = new Map(changes.map((change) => {
    const listed = change.dependsOn.filter((item) => !waiting.has(item));
    if (listed.length > 0 || change.dependsOn.includes(change.ref)) throw new Refusal("dependency_unknown", "a dependency is not part of this plan");
    const named = change.action === "deploy" ? change.bindingPreconditions?.flatMap((binding) => binding.expected === null ? [] : [binding.expected.ref]) ?? [] : [];
    return [change.ref, [...new Set([...change.dependsOn, ...mentioned(change.desired), ...named])].filter((item) => waiting.has(item) && item !== change.ref).sort(byCodePoint)];
  }));
  const done: PlannedChange[] = [];
  while (waiting.size > 0) {
    const ready = [...waiting.keys()].filter((item) => needs.get(item)!.every((need) => !waiting.has(need))).sort(byCodePoint)[0];
    if (ready === undefined) throw new Refusal("dependency_cycle", "the changes depend on each other in a circle");
    done.push({ ...waiting.get(ready)!, dependsOn: needs.get(ready)! });
    waiting.delete(ready);
  }
  return done;
}
