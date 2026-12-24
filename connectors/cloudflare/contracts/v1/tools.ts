/** The v1 catalogue: 18 tools, one closed input and one closed output schema each (issue #59). */
import { z } from "zod";
import {
  ApprovalRef, ArtifactRef, CheckId, Code, Decimal, Digest, Environment, EvidenceRef, FindingRef,
  IdempotencyKey, JobRef, Label, Page, ProfileAlias, Ref, RequestId, Text, Timestamp, unique, VersionRef, Window,
} from "./primitives.ts";

export const KINDS = [
  "account", "zone", "registration",
  "worker", "worker_domain", "worker_route", "pages_project",
  "d1_database", "r2_bucket", "kv_namespace", "queue", "do_namespace",
  "vectorize_index", "ai_model", "ai_gateway", "workflow", "container",
  "dns_record", "zone_ruleset", "account_ruleset", "access_app", "access_policy", "gateway_rule", "api_operation",
] as const;
export const Kind = z.enum(KINDS);
export type Kind = z.infer<typeof Kind>;

export const SINGLE_VIEWS = ["summary", "config", "bindings", "schema"] as const;
export const PLURAL_VIEWS = [
  "routes", "versions", "builds", "deployments", "migrations", "keys", "objects", "policies",
] as const;
export const VIEWS = [...SINGLE_VIEWS, ...PLURAL_VIEWS] as const;
export type View = (typeof VIEWS)[number];

export const ACTIONS = [
  "create", "update", "configure", "deploy", "rollback", "migrate", "rotateSecret", "retire", "remediate",
] as const;
export type Action = (typeof ACTIONS)[number];

export const MAX_DEADLINE_MS = 30_000;
const common = {
  requestId: RequestId,
  profile: ProfileAlias,
  env: Environment,
  version: z.literal(1),
  deadlineMs: z.number().int().min(1).max(MAX_DEADLINE_MS),
};
const input = <T extends z.ZodRawShape>(shape: T) => z.strictObject({ ...common, ...shape });

// Outputs ------------------------------------------------------------------------------------------------------------

const Revision = Label.nullable().describe("Provider revision, or null when the provider gives none.");
const list = <T extends z.ZodType>(item: T, max = 100) => z.array(item).max(max);
const Risk = z.enum(["low", "medium", "high", "critical"]);
export const Privilege = z.enum(["R", "S", "P", "D", "H", "X"]);
export type Privilege = z.infer<typeof Privilege>;
const JobState = z.enum(["queued", "running", "verifying", "succeeded", "failed", "stopped", "unknown"]);

export const Resource = z.strictObject({ ref: Ref, kind: Kind, label: Label, revision: Revision });
export const Field = z.strictObject({
  name: z.string().max(64).regex(/^[A-Za-z][A-Za-z0-9_.]*$/),
  value: z.union([Text, z.number().int(), z.boolean(), z.null()]),
});
const Item = z.strictObject({ ref: Ref.nullable(), label: Label, fields: list(Field, 64) });
const Edge = z.strictObject({ from: Ref, to: Ref, relation: Code });

// Catalogue ----------------------------------------------------------------------------------------------------------

export interface ToolDefinition<I extends z.ZodType = z.ZodType, O extends z.ZodType = z.ZodType> {
  readonly purpose: string;
  readonly input: I;
  readonly data: O;
  readonly privileges: readonly Privilege[];
  readonly paged: boolean;
  /** Changes something at the provider, or could. */
  readonly mutates: boolean;
}
const tool = <I extends z.ZodType, O extends z.ZodType>(definition: ToolDefinition<I, O>) => Object.freeze(definition);
const read = { mutates: false } as const;
const write = { mutates: true, paged: false } as const;

export const TOOLS = Object.freeze({
  cf_capabilities: tool({
    ...read, paged: true, privileges: ["R"],
    purpose: "List the accounts and zones assigned to the caller.",
    input: input({ accountRef: Ref.optional(), page: Page }),
    data: z.strictObject({
      profiles: list(
        z.strictObject({
          alias: ProfileAlias, env: Environment, ref: Ref, allowedKinds: unique(Kind, 0, KINDS.length),
          actions: unique(z.enum(["read", "plan", ...ACTIONS]), 0, ACTIONS.length + 2),
        }),
      ),
    }),
  }),
  cf_verify_identity: tool({
    ...read, paged: false, privileges: ["S"],
    purpose: "Check that the current principal's credential is active.",
    input: input({}),
    data: z.strictObject({
      active: z.boolean(), expiresAt: Timestamp.nullable(), verifiedScopes: list(Label), unknownScopes: list(Label),
    }),
  }),
  cf_list: tool({
    ...read, paged: true, privileges: ["R"],
    purpose: "List assigned resources of one kind.",
    input: input({ kind: Kind, parentRef: Ref.optional(), page: Page }),
    data: z.strictObject({ resources: list(Resource) }),
  }),
  cf_search: tool({
    ...read, paged: true, privileges: ["R"],
    purpose: "Search the permitted local index by literal prefix.",
    input: input({ kinds: unique(Kind, 1, KINDS.length), prefix: Text.min(1).max(64), page: Page }),
    data: z.strictObject({ matches: list(z.strictObject({ ref: Ref, field: Code, revision: Revision })) }),
  }),
  cf_inspect: tool({
    ...read, paged: true, privileges: ["R", "S"],
    purpose: "Read one resource's details and dependencies.",
    input: z.discriminatedUnion("view", [
      input({ ref: Ref, view: z.enum(SINGLE_VIEWS) }),
      input({ ref: Ref, view: z.enum(PLURAL_VIEWS), page: Page }),
    ]),
    data: z.strictObject({
      resource: Resource, view: z.enum(VIEWS), fields: list(Field, 256), items: list(Item), edges: list(Edge, 1000),
    }),
  }),
  cf_worker_source: tool({
    ...read, paged: false, privileges: ["S"],
    purpose: "Compare deployed Worker source with an approved revision. Never returns the source.",
    input: input({ ref: Ref, expectedRevision: Digest }),
    data: z.strictObject({
      contentDigest: Digest, repoDigest: Digest.nullable(), match: z.boolean(), restrictedArtifact: ArtifactRef.nullable(),
    }),
  }),
  cf_metrics: tool({
    ...read, paged: true, privileges: ["R"],
    purpose: "Aggregate one metric over a time window.",
    input: input({
      refs: unique(Ref, 1, 10),
      metric: z.enum(["requests", "cpu", "errors", "status", "dbErrors", "queueDepth", "security", "usage"]),
      window: Window, bucketSeconds: z.number().int().min(60).max(86_400), page: Page,
    }),
    data: z.strictObject({
      samples: list(
        z.strictObject({
          ref: Ref, at: Timestamp, value: Decimal, unit: Code, sampled: z.boolean(),
          coverage: z.enum(["full", "partial"]),
        }),
      ),
    }),
  }),
  cf_events: tool({
    ...read, paged: true, privileges: ["S"],
    purpose: "Read sanitized events for one resource.",
    input: input({
      ref: Ref, category: z.enum(["log", "trace", "audit", "security", "deployment"]), window: Window, page: Page,
    }),
    data: z.strictObject({
      events: list(
        z.strictObject({ at: Timestamp, type: Code, version: Label.nullable(), summary: Text, evidenceRef: EvidenceRef }),
      ),
    }),
  }),
  cf_cost: tool({
    ...read, paged: true, privileges: ["S"],
    purpose: "Attribute usage and spend for one account.",
    input: input({ accountRef: Ref, window: Window, mode: z.enum(["estimated", "reported"]), page: Page }),
    data: z.strictObject({
      items: list(
        z.strictObject({
          service: Code, quantity: Decimal, unit: Code, amountDecimal: Decimal.nullable(),
          currency: z.string().regex(/^[A-Z]{3}$/).nullable(), confidence: z.enum(["low", "medium", "high"]),
        }),
      ),
    }),
  }),
  cf_health: tool({
    ...read, paged: false, privileges: ["R"],
    purpose: "Evaluate one registered health check.",
    input: input({ ref: Ref, checkId: CheckId, window: Window }),
    data: z.strictObject({
      state: z.enum(["healthy", "degraded", "unhealthy", "unknown"]), reasons: list(Code), freshness: Timestamp.nullable(),
      version: Label.nullable(),
    }),
  }),
  cf_assess: tool({
    ...read, paged: true, privileges: ["S"],
    purpose: "Compare a stored snapshot with a rule set.",
    input: input({ snapshotDigest: Digest, ruleSetDigest: Digest, page: Page }),
    data: z.strictObject({
      findings: list(
        z.strictObject({
          id: FindingRef, ref: Ref, evidence: list(EvidenceRef, 16), severity: Risk,
          confidence: z.enum(["low", "medium", "high"]), fix: Text, verify: Text,
        }),
      ),
    }),
  }),
  cf_plan: tool({
    ...read, paged: false, privileges: ["P"],
    purpose: "Propose a change. Nothing is changed.",
    input: z.discriminatedUnion("action", [
      input({ action: z.literal("create"), parentRef: Ref, desiredDigest: Digest, baseDigest: Digest }),
      input({
        action: z.enum(["update", "configure", "deploy", "rollback", "migrate", "rotateSecret", "retire"]),
        ref: Ref, desiredDigest: Digest, baseDigest: Digest,
      }),
      input({ action: z.literal("remediate"), ref: Ref, findingId: FindingRef, desiredDigest: Digest, baseDigest: Digest }),
    ]),
    data: z.strictObject({
      planDigest: Digest, diffRef: ArtifactRef, risk: Risk, requiredGrant: Privilege, recoveryRef: ArtifactRef.nullable(),
      expiry: Timestamp,
    }),
  }),
  cf_validate: tool({
    ...read, paged: false, privileges: ["P"],
    purpose: "Check a plan for drift and impact.",
    input: input({ planDigest: Digest }),
    data: z.strictObject({
      valid: z.boolean(), blockers: list(Code), currentDigest: Digest, tests: list(Code), blastRadius: unique(Ref, 0, 100),
    }),
  }),
  cf_apply: tool({
    ...write, privileges: ["D", "H", "X"],
    purpose: "Carry out one approved plan. Refuses deploy and rollback plans.",
    input: input({ planDigest: Digest, approvalRef: ApprovalRef, idempotencyKey: IdempotencyKey }),
    data: z.strictObject({ jobRef: JobRef, state: JobState, beforeDigest: Digest }),
  }),
  cf_deploy: tool({
    ...write, privileges: ["D", "H"],
    purpose: "Release one exact Worker bundle.",
    input: input({
      planDigest: Digest, bundleDigest: Digest, approvalRef: ApprovalRef, idempotencyKey: IdempotencyKey,
    }),
    data: z.strictObject({ jobRef: JobRef, targetVersion: VersionRef, verificationRef: EvidenceRef.nullable() }),
  }),
  cf_rollback: tool({
    ...write, privileges: ["H"],
    purpose: "Restore a version that is known to be compatible.",
    input: input({
      planDigest: Digest, versionRef: VersionRef, approvalRef: ApprovalRef, idempotencyKey: IdempotencyKey,
    }),
    data: z.strictObject({ jobRef: JobRef, restoredVersion: VersionRef.nullable(), blockers: list(Code) }),
  }),
  cf_job: tool({
    ...read, paged: false, privileges: ["R", "H"],
    purpose: "Read a job's state, or stop its remaining steps.",
    input: input({ jobRef: JobRef, action: z.enum(["status", "stop"]) }),
    data: z.strictObject({
      state: JobState, steps: list(z.strictObject({ name: Code, state: JobState })), verificationRef: EvidenceRef.nullable(),
      unresolved: list(Code),
    }),
  }),
  cf_incident: tool({
    ...read, paged: false, privileges: ["P", "H"],
    purpose: "Draft an engineering incident, or submit an approved draft.",
    input: z.discriminatedUnion("mode", [
      input({ mode: z.literal("draft"), findingRefs: unique(FindingRef, 1, 50), timelineDigest: Digest }),
      input({
        mode: z.literal("submit"), findingRefs: unique(FindingRef, 1, 50), timelineDigest: Digest, approvalRef: ApprovalRef,
      }),
    ]),
    data: z.strictObject({
      issueDraftDigest: Digest,
      issueURL: z.string().max(200).regex(/^https:\/\/github\.com\/[A-Za-z0-9-]+\/[A-Za-z0-9._-]+\/issues\/[0-9]+$/).nullable(),
      dedupeKey: Digest,
    }),
  }),
});

export type ToolName = keyof typeof TOOLS;
export const TOOL_NAMES = Object.freeze(Object.keys(TOOLS)) as readonly ToolName[];
export const isToolName = (value: unknown): value is ToolName => typeof value === "string" && Object.hasOwn(TOOLS, value);

export type ToolInput<T extends ToolName = ToolName> = z.infer<(typeof TOOLS)[T]["input"]>;
export type ToolData<T extends ToolName = ToolName> = z.infer<(typeof TOOLS)[T]["data"]>;
/** A tool call as it arrives. Maps directly onto the name and arguments of an MCP `tools/call`. */
export type ToolCall = { [T in ToolName]: { readonly tool: T; readonly input: ToolInput<T> } }[ToolName];
