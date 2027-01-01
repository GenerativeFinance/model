/** Explicitly mapped REST requests, and the one reader for Cloudflare's v4 answer envelope. */
import { createHash } from "node:crypto";
import { canonical } from "../../contracts/v1/canonical.ts";
import type { Json } from "../../contracts/v1/canonical.ts";
import { ConnectorError } from "../../contracts/v1/errors.ts";
import type { ProviderRequest } from "../../contracts/v1/ports.ts";
import { API_BASE, API_VERSION } from "../../registry/registry.ts";
import type { Operation } from "../../registry/registry.ts";
import { digestMultipart, mediaType, parseJson } from "../body.ts";
import type { Answer, BuildInput, ProviderAdapter, ReceivedBody } from "./types.ts";

/** A Worker name may start with an underscore. */
const SEGMENT = /^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,254}$/;

export function pathOf(operation: Operation, values: Readonly<Record<string, string>>): string {
  return operation.path.replace(/\{([a-z_]+)\}/g, (_, name: string) => {
    const value = values[name];
    if (value === undefined || !SEGMENT.test(value) || value.includes("..")) throw new ConnectorError("request_malformed");
    return encodeURIComponent(value);
  });
}

export function queryOf({ operation, query, page }: BuildInput): Readonly<Record<string, string>> {
  for (const name of Object.keys(query)) if (!operation.query.has(name)) throw new ConnectorError("unsupported_operation");
  const all: Record<string, string> = { ...query };
  if (page && operation.paging.mode !== "none") {
    all[operation.paging.sizeKey] = String(page.size);
    const key = operation.paging.mode === "token" ? "page_token" : operation.paging.mode;
    if (page.at !== null) all[key] = page.at;
  }
  for (const name of operation.requiredQuery) if (all[name] === undefined) throw new ConnectorError("request_malformed");
  return all;
}

export const buildRest = (input: BuildInput): ProviderRequest => {
  const { operation, body } = input;
  const url = new URL(API_BASE + pathOf(operation, input.path));
  const query = queryOf(input);
  for (const name of Object.keys(query).sort()) url.searchParams.set(name, String(query[name]));
  const hasBody = body !== undefined;
  if (hasBody !== operation.requestTypes.length > 0) throw new ConnectorError("request_malformed");
  // Multipart uploads carry reviewed bundles. Only the SDK adapter encodes them.
  if (hasBody && !operation.requestTypes.includes("application/json")) throw new ConnectorError("unsupported_operation");
  return {
    operationId: operation.id,
    audience: "rest",
    method: operation.method,
    url: url.href,
    headers: {
      accept: operation.responseTypes.join(", "),
      "api-version": API_VERSION,
      ...(hasBody ? { "content-type": "application/json" } : {}),
    },
    body: hasBody ? Buffer.from(canonicalOrJson(body)) : null,
  };
};
/** Bodies may hold fractions, which the canonical form refuses. */
function canonicalOrJson(body: Json): string {
  try {
    return canonical(body);
  } catch {
    return JSON.stringify(body);
  }
}

/** A cursor travels in a URL and inside our own cursor. */
const MAX_CURSOR = 4096;
const isRecord = (value: unknown): value is Record<string, Json> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

export const errorCodesOf = (errors: Json | undefined): readonly number[] =>
  (Array.isArray(errors) ? errors : []).slice(0, 8).flatMap((error: Json) => {
    const code = isRecord(error) ? error["code"] : null;
    return typeof code === "number" && Number.isSafeInteger(code) ? [code] : [];
  });
/** Cloudflare sends some failures, authentication among them, inside an HTTP 200 answer. */
function reasonOf(errors: Json | undefined): ConnectorError {
  const codes = errorCodesOf(errors);
  const provider = { status: 200, codes };
  if (codes.includes(10_000) || codes.includes(9_109)) return new ConnectorError("provider_unauthenticated", { provider });
  if (codes.includes(10_013) || codes.includes(971)) return new ConnectorError("provider_unavailable", { provider });
  return new ConnectorError("provider_rejected", { provider });
}

export function readRest({ operation, page }: BuildInput, { headers, body }: ReceivedBody): Answer {
  const type = mediaType(headers);
  if (!operation.responseTypes.includes(type)) throw new ConnectorError("provider_schema_changed");
  const single = { items: null, next: null, total: null, gaps: [] };
  const etag = headers["etag"];
  if (type !== "application/json") {
    // Worker source. Digests replace the content here, so that no later step can see it.
    const value =
      type === "multipart/form-data"
        ? digestMultipart(body, headers["content-type"] ?? "")
        : [{ name: "body", contentDigest: createHash("sha256").update(body).digest("hex"), bytes: body.length }];
    return { ...single, value, revision: etag ?? null };
  }
  const envelope = parseJson(body);
  if (!isRecord(envelope)) throw new ConnectorError("provider_schema_changed");
  // Two deletions are documented without one of these fields. Everywhere else both are required.
  const { success = operation.envelope === "result_only" ? true : null } = envelope;
  if (typeof success !== "boolean") throw new ConnectorError("provider_schema_changed");
  if (!success) throw reasonOf(envelope["errors"]);
  if (!("result" in envelope) && operation.envelope !== "no_result") throw new ConnectorError("provider_schema_changed");
  const value = envelope["result"] ?? null;
  const revision = etag ?? null;
  if (!page) return { ...single, value, revision };

  const list = operation.itemsKey === null ? value : isRecord(value) ? value[operation.itemsKey] : null;
  if (!Array.isArray(list)) throw new ConnectorError("provider_schema_changed");
  const info = isRecord(envelope["result_info"]) ? envelope["result_info"] : {};
  const count = info["total_count"];
  const total = typeof count === "number" && Number.isSafeInteger(count) && count >= 0 ? count : null;
  const { mode } = operation.paging;
  if (mode === "none") {
    // The operation has no paging argument, but its answer can still say that there is more.
    const pages = info["total_pages"];
    const more = (total !== null && total > list.length) || (typeof pages === "number" && pages > 1);
    return { value, items: list, next: null, total: list.length, revision, gaps: more ? ["later_pages_missing"] : [] };
  }
  if (mode === "page") {
    const ordinal = info["page"];
    if (typeof ordinal === "number" && Number.isSafeInteger(ordinal) && ordinal !== Number(page.at ?? "1")) {
      throw new ConnectorError("response_interrupted");
    }
    const last = info["total_pages"];
    const pages = typeof last === "number" && Number.isSafeInteger(last) && last >= 0 ? { pages: last } : {};
    return { value, items: list, next: undefined, total, revision, gaps: [], ...pages };
  }
  const cursors = info["cursors"];
  const raw = mode === "token" ? info["next_page_token"] : isRecord(cursors) ? cursors["after"] : info["cursor"];
  if (raw !== undefined && raw !== null && (typeof raw !== "string" || raw.length > MAX_CURSOR)) throw new ConnectorError("provider_schema_changed");
  return { value, items: list, next: raw || null, total, revision, gaps: [] };
}

export const restAdapter: ProviderAdapter = { build: buildRest, read: readRest };
