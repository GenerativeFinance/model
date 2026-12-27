/**
 * Reads of configuration that posture rules need, prepared for a review and not registered. Nothing in the transport,
 * the tuples or the canary imports this file, so a proposal cannot be called. A person accepts one by adding its row to
 * `operations/reviewed.ts` and its view to `tuples.ts`; `open` lists what that person has to settle first.
 *
 * `facts` reduces an answer to what a rule needs. It drops addresses and identifiers, and it refuses an answer that has
 * another form than the published schema: a posture rule must not read silence as "not public".
 */
import { z } from "zod";
import { ConnectorError } from "../contracts/v1/errors.ts";
import type { Kind } from "../contracts/v1/tools.ts";
import recorded from "./operations/proposals.v1.json" with { type: "json" };
import type { OperationSnapshot, Snapshot } from "./spec.ts";

export type Facts = Readonly<Record<string, boolean | number>>;
export interface Proposal {
  readonly id: string;
  readonly path: string;
  readonly need: string;
  readonly kind: Kind;
  readonly sdkMethod: string;
  /** The narrowest permission that the published schema accepts, or null when it names none. */
  readonly permission: string | null;
  /** Cloudflare's own name for the needed scope. It is no permission that a token can be given. */
  readonly scope: string | null;
  /** What a reviewer has to settle. Never empty. */
  readonly open: readonly string[];
  readonly schema: OperationSnapshot;
  facts(answer: unknown): Facts;
}

const snapshots = new Map((recorded as Snapshot).operations.map((each) => [each.id, each]));
const Envelope = z.object({ success: z.literal(true), result: z.unknown() });
const reader = <T>(type: z.ZodType<T>, reduce: (value: T) => Facts) => (answer: unknown): Facts => {
  const result = type.safeParse(Envelope.safeParse(answer).data?.result);
  if (!result.success) throw new ConnectorError("provider_schema_changed");
  return reduce(result.data);
};
const WRITES: ReadonlySet<string> = new Set(["PUT", "POST", "DELETE"]);
const MODERN: ReadonlySet<string> = new Set(["1.2", "1.3"]);
const NO_GROUP = "Which token permission grants it? The schema names none, and the documentation lists only `Workers R2 Storage Read`, which also opens the objects.";
const JURISDICTION = "A bucket in a jurisdiction needs the header `cf-r2-jurisdiction`. Without it the answer may be about no bucket or another one.";
const BUCKET = "/accounts/{account_id}/r2/buckets/{bucket_name}";

const propose = (row: Omit<Proposal, "schema">): Proposal => {
  const schema = snapshots.get(row.id);
  if (!schema || schema.path !== row.path) throw new TypeError(`no recorded schema for ${row.id}`);
  return Object.freeze({ ...row, schema });
};

export const PROPOSALS: readonly Proposal[] = [
  propose({
    id: "workers.subdomain.get", path: "/accounts/{account_id}/workers/scripts/{script_name}/subdomain", need: "Whether a Worker has a public preview address",
    kind: "worker", sdkMethod: "workers.scripts.subdomain.get", permission: "Workers Metadata Read-Only", scope: null,
    open: ["Cloudflare marks this endpoint as legacy for its clients. Is the newer `workers/workers/{worker_id}` to be reviewed instead?"],
    facts: reader(z.object({ enabled: z.boolean(), previews_enabled: z.boolean() }), (r) => ({ workersDev: r.enabled, previews: r.previews_enabled })),
  }),
  propose({
    id: "r2.domains.managed.get", path: `${BUCKET}/domains/managed`, need: "Whether a bucket has a public address",
    kind: "r2_bucket", sdkMethod: "r2.buckets.domains.managed.list", permission: null, scope: "com.cloudflare.edge.r2.bucket.read", open: [NO_GROUP, JURISDICTION],
    // The address holds the identifier of the bucket, so only the switch is kept.
    facts: reader(z.object({ bucketId: z.string(), domain: z.string(), enabled: z.boolean() }), (r) => ({ publicAddress: r.enabled })),
  }),
  propose({
    id: "r2.domains.custom.list", path: `${BUCKET}/domains/custom`, need: "Custom domains of a bucket. `/custom_domains` is deprecated",
    kind: "r2_bucket", sdkMethod: "r2.buckets.domains.custom.list", permission: null, scope: "com.cloudflare.edge.r2.bucket.read",
    open: [NO_GROUP, JURISDICTION, "The schema has no paging. Is the list always complete?"],
    facts: reader(
      z.object({ domains: z.array(z.object({ enabled: z.boolean(), minTLS: z.enum(["1.0", "1.1", "1.2", "1.3"]).optional() })) }),
      ({ domains }) => ({
        customDomains: domains.length, enabledDomains: domains.filter((each) => each.enabled).length,
        // The documented default is 1.0.
        enabledWithOldTls: domains.filter((each) => each.enabled && !MODERN.has(each.minTLS ?? "1.0")).length,
      }),
    ),
  }),
  propose({
    id: "r2.cors.get", path: `${BUCKET}/cors`, need: "Which sites may read a bucket from a browser",
    kind: "r2_bucket", sdkMethod: "r2.buckets.cors.get", permission: null, scope: null,
    open: [NO_GROUP, JURISDICTION, "What does a bucket without rules answer? The schema does not require `rules`, so an answer without it is refused here."],
    facts: reader(
      z.object({ rules: z.array(z.object({ allowed: z.object({ methods: z.array(z.enum(["GET", "PUT", "POST", "DELETE", "HEAD"])), origins: z.array(z.string()) }) })) }),
      ({ rules }) => {
        const open = rules.filter(({ allowed }) => allowed.origins.includes("*"));
        return { rules: rules.length, anyOrigin: open.length > 0, writesFromAnyOrigin: open.some(({ allowed }) => allowed.methods.some((name) => WRITES.has(name))) };
      },
    ),
  }),
];

/** The recorded schemas of the proposals, to compare with a newer document. */
export const proposalSnapshot = recorded as Snapshot;
