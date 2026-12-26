/**
 * What one observation of the provider proves: which state of a resource was seen, how much of an account was listed, and
 * which Worker versions served. Sessions C, D and E pass these to each other, so that nobody has to guess what a missing
 * value means. None of them qualifies anything, and none holds a provider identifier.
 */
import { z } from "zod";
import { servingDigest } from "./change.ts";
import { Code, Count, Digest, Label, Ref, Timestamp } from "./primitives.ts";
import { KINDS } from "./tools.ts";
import type { Kind } from "./tools.ts";

const observed = {
  observed_at: Timestamp,
  /** `mock` stays `mock` in everything that is derived from it. */
  integration: z.enum(["mock", "live"]),
  /** `REGISTRY_DIGEST` of the connector that read it. */
  registry: Digest,
};

// Revision of a resource ----------------------------------------------------------------------------------------------

export const SourceRevision = z
  .strictObject({
    contract: z.literal("gefi.cloudflare.source-revision.v1"), ...observed,
    ref: Ref, kind: z.enum(KINDS), operation: Label.min(1),
    /** `etag` and `version` come from the provider, `content` is our digest over the answer, `none` means that nothing identifies the state. */
    basis: z.enum(["etag", "version", "content", "none"]),
    digest: Digest.nullable(),
  })
  .refine((each) => (each.basis === "none") === (each.digest === null), "a digest needs a basis, and a basis a digest");
export type SourceRevision = z.infer<typeof SourceRevision>;

/**
 * `changed` and `same` are claims about one resource, read the same way. Everything else is `unknown`: another operation, basis
 * or registry can give another digest for the same state, and a mock says nothing about the real provider.
 */
export function compareRevisions(before: SourceRevision, after: SourceRevision): "same" | "changed" | "unknown" {
  const alike = (["ref", "kind", "operation", "basis", "integration", "registry"] as const).every((name) => before[name] === after[name]);
  if (!alike || before.digest === null || after.digest === null) return "unknown";
  if (Date.parse(after.observed_at) < Date.parse(before.observed_at)) return "unknown";
  return before.digest === after.digest ? "same" : "changed";
}

// Inventory that may be partial ---------------------------------------------------------------------------------------

export const InventoryPart = z
  .strictObject({
    kind: z.enum(KINDS), operation: Label.min(1),
    /** The zone for kinds that live in one, otherwise null. */
    parent_ref: Ref.nullable(),
    state: z.enum(["complete", "partial", "denied", "failed", "not_attempted"]),
    seen: Count,
    gaps: z.array(Code).max(32),
    /** What this list leaves out however far it is read. */
    blind_spot: Code.nullable(),
  })
  .refine((part) => (part.state === "complete") === (part.gaps.length === 0), "complete means no gap, and anything else names one")
  .refine((part) => part.state === "complete" || part.state === "partial" || part.seen === 0, "a list that was not read has seen nothing");
export type InventoryPart = z.infer<typeof InventoryPart>;

const placeOf = ({ kind, parent_ref: parent }: Pick<InventoryPart, "kind" | "parent_ref">) => `${kind}\n${parent ?? ""}`;
export const InventoryCoverage = z
  .strictObject({
    contract: z.literal("gefi.cloudflare.inventory-coverage.v1"), ...observed,
    account_ref: Ref,
    parts: z.array(InventoryPart).max(1000),
  })
  .refine(({ parts }) => new Set(parts.map(placeOf)).size === parts.length, "one entry for each kind and place");
export type InventoryCoverage = z.infer<typeof InventoryCoverage>;

/**
 * May a resource that is missing from this inventory be called absent? Only after a complete list without a blind spot.
 * A kind that nobody listed is `unknown` as well, never empty.
 */
export function absence(inventory: InventoryCoverage, kind: Kind, parentRef: string | null = null): "proven" | "unknown" {
  const part = inventory.parts.find((each) => placeOf(each) === placeOf({ kind, parent_ref: parentRef }));
  return part?.state === "complete" && part.blind_spot === null ? "proven" : "unknown";
}

// What served ---------------------------------------------------------------------------------------------------------

const Share = z.string().regex(/^(?:100|[1-9]?[0-9])(?:\.[0-9]{1,6})?$/).describe("Percent, exact decimal text. The provider allows fractions.");
const millionths = (share: string): number => {
  const [whole = "0", part = ""] = share.split(".");
  return Number(whole) * 1_000_000 + Number(part.padEnd(6, "0"));
};
export const DeploymentEvidence = z
  .strictObject({
    contract: z.literal("gefi.cloudflare.deployment-evidence.v1"), ...observed,
    /** The Worker. */
    ref: Ref,
    serving: z.array(z.strictObject({ version: z.string().regex(/^ref_[0-9a-f]{40}$/), percent: Share })).min(1).max(2),
    /** `servingDigest`, as plans use it. Null when a share is not a whole percent, which no plan can name. */
    state_digest: Digest.nullable(),
    audit_id: Label.min(1),
    /** Always false. A person decides about qualification, with this as one input. */
    qualifies: z.literal(false),
  })
  .refine(({ serving }) => new Set(serving.map((each) => each.version)).size === serving.length, "a version is listed once")
  .refine(({ serving }) => serving.reduce((sum, each) => sum + millionths(each.percent), 0) === 100_000_000, "shares add up to 100")
  .refine(({ ref, serving, state_digest: state }) => state === stateOf(ref, serving), "the digest does not belong to these shares");
export type DeploymentEvidence = z.infer<typeof DeploymentEvidence>;

/** `worker` is the handle that plans use for the Worker. */
export function stateOf(worker: string, serving: readonly { readonly version: string; readonly percent: string }[]): string | null {
  if (!serving.every((each) => millionths(each.percent) % 1_000_000 === 0)) return null;
  return servingDigest(worker, serving.map(({ version, percent }) => ({ version, percent: millionths(percent) / 1_000_000 })));
}

/**
 * Does the evidence show that a planned state serves? Old evidence and evidence from the future show nothing. The answer
 * repeats where the evidence comes from, so that a mock cannot pass for a real deployment.
 */
export function serves(
  evidence: DeploymentEvidence, planned: { readonly ref: string; readonly stateDigest: string }, now: number, maxAgeMs: number,
): { readonly state: "serving" | "different" | "unknown"; readonly integration: "mock" | "live" } {
  const age = now - Date.parse(evidence.observed_at);
  const usable = evidence.ref === planned.ref && age >= 0 && age <= maxAgeMs;
  return { state: !usable ? "unknown" : evidence.state_digest === planned.stateDigest ? "serving" : "different", integration: evidence.integration };
}
