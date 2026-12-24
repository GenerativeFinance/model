/** The one result shape. `ok` and `partial` carry data; `error` carries a sanitized error and no data. */
import { z } from "zod";
import { ERROR_CODES, REASONS } from "./errors.ts";
import type { Reason } from "./errors.ts";
import { ArtifactRef, Code, Count, Cursor, Digest, EvidenceRef, Label, RequestId, Text, Timestamp } from "./primitives.ts";
import { TOOL_NAMES, TOOLS } from "./tools.ts";
import type { ToolData, ToolName } from "./tools.ts";

export const CONTRACT = "gefi.cloudflare.result.v1";
export const MAX_INLINE_BYTES = 256 * 1024;

export const Coverage = z.strictObject({
  complete: z.boolean(),
  gaps: z.array(Code).max(32),
  nextCursor: Cursor.nullable(),
});
export type Coverage = z.infer<typeof Coverage>;

const head = {
  contract: z.literal(CONTRACT),
  tool: z.enum(TOOL_NAMES as [ToolName, ...ToolName[]]).nullable(),
  requestId: RequestId.nullable(),
  observedAt: Timestamp,
  integration: z.enum(["mock", "live"]).describe("Results from a mock never qualify anything."),
  source: z.strictObject({ registry: Digest, apiVersion: Label, revision: Digest.nullable() }),
  policyRevision: Label.nullable(),
  auditId: Label.nullable(),
  costUnits: Count.describe("Requests sent to the provider, retries included."),
};
const answered = {
  ...head,
  coverage: Coverage,
  evidence: z.array(EvidenceRef).max(64),
  artifact: ArtifactRef.nullable().describe("Set when the data was too large to return inline."),
};

export const FailureResult = z.strictObject({
  ...head,
  status: z.literal("error"),
  error: z.strictObject({
    code: z.enum(ERROR_CODES),
    reason: z.enum(Object.keys(REASONS) as [Reason, ...Reason[]]),
    message: Text,
    retryable: z.boolean(),
    retryAfterMs: Count.nullable(),
  }),
});
export type FailureResult = z.infer<typeof FailureResult>;

/** Built per tool, so that the published schema ties a tool's name to its data. */
export const answerSchema = <T extends ToolName>(tool: T) =>
  z.strictObject({
    ...answered,
    tool: z.literal(tool),
    status: z.enum(["ok", "partial"]),
    data: TOOLS[tool].data.nullable().describe("Null only when `artifact` is set."),
  });

const answerBase = z.strictObject({ ...answered, status: z.enum(["ok", "partial"]) });
export type Answer<T extends ToolName = ToolName> = T extends ToolName
  ? Omit<z.infer<typeof answerBase>, "tool"> & { readonly tool: T; readonly data: ToolData<T> | null }
  : never;
export type Result<T extends ToolName = ToolName> = Answer<T> | FailureResult;
