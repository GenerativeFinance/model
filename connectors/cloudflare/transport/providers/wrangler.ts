/**
 * Release evidence: the file Wrangler writes when `WRANGLER_OUTPUT_FILE_PATH` is set. Reviewed against Wrangler 4.177.0.
 * This adapter reads a stored file and checks its digest. It cannot start Wrangler.
 */
import { z } from "zod";
import type { Json } from "../../contracts/v1/canonical.ts";
import { sha256 } from "../../contracts/v1/canonical.ts";
import { ConnectorError } from "../../contracts/v1/errors.ts";
import type { ProviderAdapter } from "./types.ts";

const id = z.string().max(64).nullish();
const Entry = z.discriminatedUnion("type", [
  z.object({ type: z.literal("wrangler-session"), version: z.literal(1), wrangler_version: z.string().max(32) }),
  z.object({
    type: z.literal("version-upload"), version: z.literal(1), worker_name: z.string().max(255).nullable(), version_id: id,
  }),
  z.object({
    type: z.literal("version-deploy"), version: z.literal(1), worker_name: z.string().max(255).nullable(), deployment_id: id,
    version_traffic: z.record(z.string().max(64), z.number().min(0).max(100)),
  }),
  z.object({ type: z.literal("deploy"), version: z.literal(1), worker_name: z.string().max(255).nullable(), version_id: id }),
  z.object({ type: z.literal("command-failed"), version: z.literal(1) }),
]);

export const WRANGLER_REVIEWED = "4.177.0";
const SCHEME = "wrangler-evidence:";

export const wranglerAdapter: ProviderAdapter = {
  build({ operation, body }) {
    const wanted = typeof body === "object" && body !== null && !Array.isArray(body) ? (body as Record<string, Json>)["digest"] : null;
    if (typeof wanted !== "string" || !/^[0-9a-f]{64}$/.test(wanted)) throw new ConnectorError("request_malformed");
    return { operationId: operation.id, audience: "wrangler" as const, method: "GET", url: SCHEME + wanted, headers: {}, body: null };
  },

  read({ target, body: input }, { body }) {
    const text = body.toString("utf8");
    if (sha256(text) !== (input as Record<string, Json>)["digest"]) throw new ConnectorError("source_changed");
    const lines = text.split("\n").filter((line) => line !== "");
    const entries = lines.map((line) => {
      let raw: unknown;
      try {
        raw = JSON.parse(line);
      } catch {
        throw new ConnectorError("response_interrupted");
      }
      const entry = Entry.safeParse(raw);
      if (!entry.success) throw new ConnectorError("provider_schema_changed");
      return entry.data;
    });
    const [session, ...rest] = entries;
    if (session?.type !== "wrangler-session" || rest.some((entry) => entry.type === "wrangler-session")) {
      throw new ConnectorError("provider_schema_changed");
    }
    // Evidence about another Worker must not count for this one.
    if (rest.some((entry) => "worker_name" in entry && entry.worker_name !== target.nativeId)) throw new ConnectorError("resource_not_assigned");
    const value = { wranglerVersion: session.wrangler_version, failed: rest.some((e) => e.type === "command-failed"), entries: rest };
    const gaps = session.wrangler_version === WRANGLER_REVIEWED ? [] : ["wrangler_version_not_reviewed"];
    return { value: value as unknown as Json, items: null, next: null, total: rest.length, revision: null, gaps };
  },
};
export const evidenceDigestOf = (url: string): string => url.slice(SCHEME.length);
