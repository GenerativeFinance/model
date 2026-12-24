/** Shared value types. Patterns are anchored and carry into the generated JSON Schemas. */
import { z } from "zod";

/** Opaque handle. A raw Cloudflare identifier (32 hex digits or a UUID) is refused by shape. */
const HANDLE =
  /^(?![0-9a-f]{32}$)(?![0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$)[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$/;

const handle = (description: string) => z.string().min(3).max(96).regex(HANDLE).describe(description);

export const Ref = handle("Opaque handle of a resource assigned to the caller's project.");
export const ProfileAlias = handle("Assigned profile alias.");
export const JobRef = handle("Opaque handle of a job.");
export const ApprovalRef = handle("Handle of a human approval. It grants nothing by itself.");
export const VersionRef = handle("Opaque handle of a Worker version.");
export const EvidenceRef = handle("Opaque handle of stored evidence.");
export const ArtifactRef = handle("Opaque handle of a restricted artifact.");
export const FindingRef = handle("Opaque handle of a finding.");
export const CheckId = handle("Registered health check.");
export const Code = z.string().max(64).regex(/^[a-z][a-z0-9_]*$/);
export const Digest = z.string().regex(/^[0-9a-f]{64}$/).describe("SHA-256, lower-case hex.");
export const RequestId = z.string().regex(/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
export const IdempotencyKey = z.string().regex(/^[A-Za-z0-9_-]{16,128}$/);
export const Environment = z.enum(["dev", "staging", "prod"]);
export const Cursor = z.string().max(4096).regex(/^[A-Za-z0-9_-]+$/).describe("Opaque continuation. Do not parse.");
export const Count = z.number().int().min(0).max(Number.MAX_SAFE_INTEGER);
export const Decimal = z.string().max(40).regex(/^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$/).describe("Exact decimal number.");
// Printable text only: no control, bidirectional or line separator characters.
export const Text = z.string().max(1024).regex(/^[^\p{Cc}\p{Cs}\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]*$/u);
export const Label = Text.max(256);
export const Timestamp = z
  .string()
  .regex(/^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$/)
  .refine((text) => {
    const at = new Date(text);
    return !Number.isNaN(at.getTime()) && at.toISOString().replace(".000Z", "Z") === text;
  }, "not a real UTC time");

export const MAX_WINDOW_MS = 24 * 60 * 60 * 1000;
export const Window = z
  .strictObject({ start: Timestamp, end: Timestamp })
  .refine(({ start, end }) => {
    const span = Date.parse(end) - Date.parse(start);
    return span > 0 && span <= MAX_WINDOW_MS;
  }, "must be longer than zero and at most 24 hours")
  .describe("UTC, start included and end excluded. At most 24 hours.");

export const Page = z.strictObject({ limit: z.number().int().min(1).max(100), cursor: Cursor.optional() });

export const unique = <T extends z.ZodType<string>>(item: T, min: number, max: number) =>
  z
    .array(item)
    .min(min)
    .max(max)
    .refine((items) => new Set(items).size === items.length, "must not repeat")
    .meta({ uniqueItems: true });

export type Environment = z.infer<typeof Environment>;
export type Window = z.infer<typeof Window>;
export type Page = z.infer<typeof Page>;
