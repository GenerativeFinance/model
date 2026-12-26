/**
 * Multipart bodies for Worker versions and settings. Cloudflare wants the configuration as one JSON part. The SDK would
 * split it into bracket fields such as `metadata[main_module]`, so the connector writes these two bodies itself.
 */
import { sha256 } from "../../contracts/v1/canonical.ts";
import type { Json } from "../../contracts/v1/canonical.ts";
import { ConnectorError } from "../../contracts/v1/errors.ts";

/** Operation → name of its JSON part, and whether module files may come with it. */
export const MULTIPART: Readonly<Record<string, { readonly part: string; readonly files: boolean }>> = {
  "workers.versions.create": { part: "metadata", files: true },
  "workers.settings.edit": { part: "settings", files: false },
};
/** The media types that the pinned schema lists for `files`. */
const MODULE_TYPES = [
  "application/javascript+module", "text/javascript+module", "application/javascript", "text/javascript", "text/x-python",
  "text/x-python-requirement", "application/wasm", "text/plain", "application/octet-stream", "application/source-map",
];
/** No quote, control character or line break, so a name cannot leave its header. */
const FILE_NAME = /^[A-Za-z0-9_][A-Za-z0-9_./@+-]{0,254}$/;

const isRecord = (value: Json | undefined): value is Readonly<Record<string, Json>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const malformed = () => new ConnectorError("request_malformed");

interface Part {
  readonly headers: string;
  readonly content: Buffer;
}

/** One module: `{ name, type, base64 }`. */
function filePart(file: Json): Part {
  if (!isRecord(file) || Object.keys(file).sort().join() !== "base64,name,type") throw malformed();
  const { name, type, base64 } = file;
  if (typeof name !== "string" || !FILE_NAME.test(name) || typeof type !== "string" || !MODULE_TYPES.includes(type)) throw malformed();
  if (typeof base64 !== "string") throw malformed();
  const content = Buffer.from(base64, "base64");
  if (content.toString("base64") !== base64) throw malformed();
  return { headers: `content-disposition: form-data; name="${name}"; filename="${name}"\r\ncontent-type: ${type}`, content };
}

/** The same input always gives the same bytes. */
export function multipartBody(operationId: string, body: Json): { readonly type: string; readonly bytes: Buffer } {
  const shape = MULTIPART[operationId];
  if (!shape || !isRecord(body)) throw malformed();
  const { [shape.part]: config, files = [], ...rest } = body;
  // Neither endpoint applies a change of Durable Object classes, and both take bindings over from the newest upload only.
  if (isRecord(config) && ("migrations" in config || "exports" in config)) throw new ConnectorError("unsupported_operation");
  const inherited = isRecord(config) && Array.isArray(config["bindings"]) ? config["bindings"].filter((each: Json) => isRecord(each) && each["type"] === "inherit") : [];
  if (inherited.some((each: Json) => isRecord(each) && (each["version_id"] ?? "latest") !== "latest")) throw new ConnectorError("unsupported_operation");
  if (!isRecord(config) || Object.keys(rest).length > 0 || !Array.isArray(files) || (files.length > 0 && !shape.files)) throw malformed();
  const parts: Part[] = [
    { headers: `content-disposition: form-data; name="${shape.part}"\r\ncontent-type: application/json`, content: Buffer.from(JSON.stringify(config)) },
    ...files.map(filePart),
  ];
  if (new Set(parts.map((part) => part.headers.split("\r\n")[0])).size !== parts.length) throw malformed();
  const boundary = `gefi-${sha256(JSON.stringify(body)).slice(0, 40)}`;
  if (parts.some((part) => part.content.includes(boundary))) throw malformed();
  const bytes = Buffer.concat([
    ...parts.flatMap((part) => [Buffer.from(`--${boundary}\r\n${part.headers}\r\n\r\n`), part.content, Buffer.from("\r\n")]),
    Buffer.from(`--${boundary}--\r\n`),
  ]);
  return { type: `multipart/form-data; boundary=${boundary}`, bytes };
}
