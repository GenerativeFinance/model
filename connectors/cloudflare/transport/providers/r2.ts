/**
 * Object names and sizes from R2's S3 interface (`ListObjectsV2`). Object contents are never requested. The signature is
 * made by the credential port, so this file has no key and no signing code.
 */
import type { Json } from "../../contracts/v1/canonical.ts";
import { ConnectorError } from "../../contracts/v1/errors.ts";
import { mediaType } from "../body.ts";
import type { ProviderAdapter } from "./types.ts";

const JURISDICTIONS = new Set(["eu", "fedramp", "us"]);
const ENTITIES: Readonly<Record<string, string>> = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'" };

const text = (raw: string): string =>
  raw.replace(/&([^;&]{0,10})(;?)/g, (_, name: string, end: string) => {
    const known = end ? ENTITIES[name] : undefined;
    const number = end ? /^#(?:x([0-9a-f]{1,6})|([0-9]{1,7}))$/i.exec(name) : null;
    if (known !== undefined) return known;
    const code = number ? Number.parseInt(number[1] ?? number[2] ?? "", number[1] ? 16 : 10) : Number.NaN;
    if (!(code <= 0x10ffff)) throw new ConnectorError("provider_schema_changed");
    return String.fromCodePoint(code);
  });

type Element = { readonly name: string; readonly text: string; readonly children: readonly Element[] };

/** A reader for the flat documents S3 returns. It has no DTD, entity definition, CDATA or processing support at all. */
export function parseXml(source: string): Element {
  const body = source.replace(/^\ufeff?\s*<\?xml [^<>]*\?>/, "");
  const token = /<(\/?)([A-Za-z][A-Za-z0-9]*)((?:\s+[A-Za-z:]+="[^"<]*")*)\s*(\/?)>|([^<]+)/gy;
  const root = { name: "", text: "", children: [] as Element[] };
  const stack: { name: string; text: string; children: Element[] }[] = [root];
  let at = 0;
  for (let match = token.exec(body); match; match = token.exec(body)) {
    at = token.lastIndex;
    const [, close, name = "", , empty, characters] = match;
    const top = stack.at(-1)!;
    if (characters !== undefined) top.text += text(characters);
    else if (close) {
      if (stack.length < 2 || top.name !== name) throw new ConnectorError("provider_schema_changed");
      stack.pop();
    } else {
      const element = { name, text: "", children: [] };
      top.children.push(element);
      if (!empty) stack.push(element);
      if (stack.length > 8) throw new ConnectorError("provider_schema_changed");
    }
  }
  if (stack.length > 1 && at === body.length) throw new ConnectorError("response_interrupted");
  const [only] = root.children;
  if (at !== body.length || !only || root.children.length !== 1) throw new ConnectorError("provider_schema_changed");
  return only;
}

const child = (element: Element, name: string): string | undefined => element.children.find((each) => each.name === name)?.text;

export const r2Adapter: ProviderAdapter = {
  build({ operation, target, query, page }) {
    const jurisdiction = target.otherIds?.["jurisdiction"];
    if (!/^[0-9a-f]{32}$/.test(target.accountId) || (jurisdiction !== undefined && !JURISDICTIONS.has(jurisdiction))) {
      throw new ConnectorError("request_malformed");
    }
    if (!/^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(target.nativeId) || Object.keys(query).length) {
      throw new ConnectorError("request_malformed");
    }
    const host = [target.accountId, jurisdiction, "r2.cloudflarestorage.com"].filter(Boolean).join(".");
    const url = new URL(`https://${host}/${target.nativeId}`);
    if (page?.at) url.searchParams.set("continuation-token", page.at);
    url.searchParams.set("encoding-type", "url");
    url.searchParams.set("list-type", "2");
    url.searchParams.set("max-keys", String(page?.size ?? 100));
    return {
      operationId: operation.id, audience: "r2-s3" as const, method: "GET", url: url.href,
      headers: { accept: "application/xml" }, body: null,
    };
  },

  read({ target }, { headers, body }) {
    if (!["application/xml", "text/xml"].includes(mediaType(headers))) throw new ConnectorError("provider_schema_changed");
    const root = parseXml(body.toString("utf8"));
    const truncated = child(root, "IsTruncated");
    if (root.name !== "ListBucketResult" || child(root, "Name") !== target.nativeId || !/^(true|false)$/.test(truncated ?? "")) {
      throw new ConnectorError("provider_schema_changed");
    }
    const items = root.children
      .filter((element) => element.name === "Contents")
      .map((element): Json => {
        const [key, size, etag, modified] = ["Key", "Size", "ETag", "LastModified"].map((name) => child(element, name));
        if (key === undefined || !/^\d{1,15}$/.test(size ?? "")) throw new ConnectorError("provider_schema_changed");
        let name: string;
        try {
          name = decodeURIComponent(key.replaceAll("+", " "));
        } catch {
          throw new ConnectorError("provider_schema_changed");
        }
        return { key: name, size: Number(size), etag: etag?.replaceAll('"', "") ?? null, last_modified: modified ?? null };
      });
    const next = child(root, "NextContinuationToken") ?? null;
    if (truncated === "true" && !next) throw new ConnectorError("provider_schema_changed");
    return { value: items, items, next: truncated === "true" ? next : null, total: null, revision: null, gaps: [] };
  },
};
