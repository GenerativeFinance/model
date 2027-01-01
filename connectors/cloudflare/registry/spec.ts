/**
 * Take the few facts the connector needs from a Cloudflare OpenAPI document: parameters, content types, accepted
 * permissions, deprecation, and digests of the request and response schemas.
 */
import { sha256 } from "../contracts/v1/canonical.ts";
import { REST_ROWS } from "./operations/reviewed.ts";
import type { Method } from "./operations/reviewed.ts";

type Any = Record<string, unknown>;

export interface QueryParameter {
  readonly name: string;
  readonly required: boolean;
  readonly min: number | null;
  readonly max: number | null;
  /** Digest of the argument's schema, so that a new type or another set of values shows up. */
  readonly schemaDigest: string;
}
export interface OperationSnapshot {
  readonly id: string;
  readonly method: Method;
  readonly path: string;
  readonly permissions: readonly string[];
  readonly query: readonly QueryParameter[];
  /** Digest of the names and schemas of the path arguments, in their order. */
  readonly pathDigest: string;
  readonly requiredHeaders: readonly string[];
  readonly requestTypes: readonly string[];
  readonly responseTypes: readonly string[];
  readonly resultInfo: readonly string[];
  readonly requestDigest: string | null;
  readonly responseDigest: string;
  readonly deprecated: boolean;
  /** Cloudflare's own marker for its generated clients. `deprecated` there means that a newer endpoint exists. */
  readonly availability: string | null;
  readonly envelope: "v4" | "result_only" | "no_result";
}
export const SNAPSHOT_CONTRACT = "gefi.cloudflare.operations.v1";

export interface Snapshot {
  readonly contract: typeof SNAPSHOT_CONTRACT;
  readonly source: {
    readonly repository: string;
    readonly commit: string;
    readonly blob: string;
    readonly documentVersion: string;
    readonly reviewedOn: string;
  };
  readonly operations: readonly OperationSnapshot[];
}

/** Index reviewed rows without allowing two definitions to claim the same operation. */
export function indexOperations<T extends { readonly id: string }>(entries: readonly T[]): ReadonlyMap<string, T> {
  const indexed = new Map<string, T>();
  for (const entry of entries) {
    if (indexed.has(entry.id)) throw new Error(`duplicate operation ${entry.id}`);
    indexed.set(entry.id, entry);
  }
  return indexed;
}

/** JSON with sorted keys. Unlike the canonical form it allows fractions, which schemas may contain. */
function stable(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stable).join(",")}]`;
  if (typeof value !== "object" || value === null) return JSON.stringify(value) ?? "null";
  const record = value as Any;
  const keys = Object.keys(record).sort();
  return `{${keys.map((key) => `${JSON.stringify(key)}:${stable(record[key])}`).join(",")}}`;
}

const PROSE = new Set(["description", "summary", "title", "example", "examples", "externalDocs"]);
const withoutProse = (value: unknown, inProperties = false): unknown => {
  if (Array.isArray(value)) return value.map((item) => withoutProse(item));
  if (typeof value !== "object" || value === null) return value;
  // Under `properties`, "title" and "description" are names of real fields.
  const kept = Object.entries(value).filter(([key]) => inProperties || (!PROSE.has(key) && !key.startsWith("x-")));
  return Object.fromEntries(kept.map(([key, item]) => [key, withoutProse(item, !inProperties && key === "properties")]));
};

export class SpecReader {
  readonly #document: Any;
  readonly #paths: ReadonlyMap<string, readonly [string, Any]>;

  constructor(document: unknown) {
    this.#document = document as Any;
    const shape = (path: string) => path.replace(/\{[^}]*\}/g, "{}");
    this.#paths = new Map(Object.entries(this.#document["paths"] as Any).map(([path, item]) => [shape(path), [path, item as Any]]));
  }

  #pointer(ref: string): unknown {
    let at: unknown = this.#document;
    for (const part of ref.slice(2).split("/")) {
      at = (at as Any | undefined)?.[part.replaceAll("~1", "/").replaceAll("~0", "~")];
    }
    return at;
  }

  #resolve(value: unknown): Any {
    let at = value;
    for (let hops = 0; hops < 20 && typeof (at as Any | undefined)?.["$ref"] === "string"; hops += 1) {
      at = this.#pointer((at as { $ref: string }).$ref);
    }
    return (at ?? {}) as Any;
  }

  /** Digest of a schema and everything it refers to. Wording changes do not affect it. */
  #digest(value: unknown): string {
    const seen = new Map<string, unknown>();
    const visit = (node: unknown): void => {
      if (Array.isArray(node)) return node.forEach(visit);
      if (typeof node !== "object" || node === null) return;
      const ref = (node as Any)["$ref"];
      if (typeof ref === "string" && !seen.has(ref)) {
        const target = withoutProse(this.#pointer(ref));
        seen.set(ref, target);
        visit(target);
      }
      Object.values(node).forEach(visit);
    };
    const root = withoutProse(value);
    visit(root);
    return sha256(stable({ root, refs: Object.fromEntries(seen) }));
  }

  #parameterDigest(parameter: Any, defaultStyle: "form" | "simple"): string {
    const schema = parameter["schema"] ?? null;
    const style = parameter["style"] ?? defaultStyle;
    const explode = parameter["explode"] ?? (style === "form");
    const allowReserved = parameter["allowReserved"] ?? false;
    const allowEmptyValue = parameter["allowEmptyValue"] ?? false;
    const content = parameter["content"] ?? null;
    if (style === defaultStyle && explode === (defaultStyle === "form") && !allowReserved && !allowEmptyValue && content === null) {
      return this.#digest(schema);
    }
    return this.#digest({ schema, style, explode, allowReserved, allowEmptyValue, content });
  }

  #properties(schema: unknown, depth = 0): Any {
    const at = this.#resolve(schema);
    if (depth > 8) return {};
    const parts = [...((at["allOf"] as unknown[]) ?? []), ...((at["oneOf"] ?? at["anyOf"] ?? []) as unknown[]).slice(0, 1)];
    return Object.assign({}, ...parts.map((part) => this.#properties(part, depth + 1)), at["properties"]) as Any;
  }

  operation(id: string, method: Method, path: string): OperationSnapshot | null {
    const [original, item] = this.#paths.get(path.replace(/\{[^}]*\}/g, "{}")) ?? ["", undefined];
    const operation = item?.[method.toLowerCase()] as Any | undefined;
    if (!item || !operation) return null;
    // OpenAPI gives the operation-level parameter precedence over a path-level parameter of the same (in, name).
    const effective = new Map<string, Any>();
    for (const value of [...((item["parameters"] as unknown[]) ?? []), ...((operation["parameters"] as unknown[]) ?? [])]) {
      const parameter = this.#resolve(value);
      const where = String(parameter["in"]);
      const name = String(parameter["name"]);
      effective.set(`${where}:${where === "header" ? name.toLowerCase() : name}`, parameter);
    }
    const parameters = [...effective.values()];
    const bound = (schema: Any, key: string) => (typeof schema[key] === "number" ? (schema[key] as number) : null);
    const query = parameters
      .filter((parameter) => parameter["in"] === "query")
      .map((parameter) => {
        const schema = this.#resolve(parameter["schema"]);
        return {
          name: String(parameter["name"]),
          required: parameter["required"] === true,
          min: bound(schema, "minimum"),
          max: bound(schema, "maximum"),
          schemaDigest: this.#parameterDigest(parameter, "form"),
        };
      })
      .sort((a, b) => (a.name < b.name ? -1 : 1));
    const responses = operation["responses"] as Any;
    const success = Object.keys(responses).filter((status) => status.startsWith("2")).sort();
    const [primary] = success;
    const response = this.#resolve(primary ? responses[primary] : {});
    const responseDigest = success.length === 1 && primary === "200" ? this.#digest(response)
      : this.#digest({ success: Object.fromEntries(success.map((status) => [status, responses[status]])) });
    const content = (response["content"] ?? {}) as Any;
    const json = (content["application/json"] ?? {}) as Any;
    const fields = this.#properties(json["schema"]);
    const availability = operation["x-fern-availability"];
    const requestBody = operation["requestBody"] ? this.#resolve(operation["requestBody"]) : null;
    return {
      id,
      method,
      path,
      permissions: [...((operation["x-api-token-group"] as string[] | null) ?? [])].sort(),
      query,
      pathDigest: sha256(stable([...path.matchAll(/\{([^}]*)\}/g)].map(([, name], place) => {
        // The register and the schema may name an argument differently, so its place counts.
        const theirs = [...original.matchAll(/\{([^}]*)\}/g)][place]?.[1];
        const found = parameters.find((parameter) => parameter["in"] === "path" && parameter["name"] === theirs);
        return [name ?? "", this.#parameterDigest(found ?? {}, "simple")];
      }))),
      requiredHeaders: parameters
        .filter((parameter) => parameter["in"] === "header" && parameter["required"] === true)
        .map((parameter) => String(parameter["name"]).toLowerCase())
        .sort(),
      requestTypes: Object.keys((requestBody?.["content"] ?? {}) as Any).sort(),
      responseTypes: Object.keys(content).sort(),
      resultInfo: Object.keys(this.#properties(fields["result_info"])).sort(),
      requestDigest: requestBody ? this.#digest(requestBody) : null,
      responseDigest,
      deprecated: operation["deprecated"] === true || Boolean(operation["x-stainless-deprecation-message"] ?? operation["x-sunset"]),
      availability: typeof availability === "string" ? availability : null,
      // Answers that are not JSON have no envelope at all.
      envelope: !("application/json" in content) || ("success" in fields && "result" in fields) ? "v4" : "success" in fields ? "no_result" : "result_only",
    };
  }

  snapshot(source: Omit<Snapshot["source"], "documentVersion">): { snapshot: Snapshot; missing: string[] } {
    const missing: string[] = [];
    const operations = REST_ROWS.flatMap(([id, , , method, path]) => {
      const found = this.operation(id, method, path);
      if (!found) missing.push(id);
      return found ? [found] : [];
    });
    const documentVersion = String((this.#document["info"] as Any | undefined)?.["version"]);
    return { snapshot: { contract: SNAPSHOT_CONTRACT, source: { ...source, documentVersion }, operations }, missing };
  }
}
