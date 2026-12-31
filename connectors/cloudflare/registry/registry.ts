/** The closed set of provider operations, compiled from the reviewed list and the reviewed schema snapshot. */
import snapshotFile from "./operations/snapshot.v1.json" with { type: "json" };
import { digest } from "../contracts/v1/canonical.ts";
import type { Audience } from "../contracts/v1/ports.ts";
import type { Privilege } from "../contracts/v1/tools.ts";
import { HOLDS, REST_ROWS } from "./operations/reviewed.ts";
import type { Family, Method, RestOperationId } from "./operations/reviewed.ts";
import { indexOperations, SNAPSHOT_CONTRACT } from "./spec.ts";
import type { OperationSnapshot, Snapshot } from "./spec.ts";

export const API_VERSION = "2026-12-24";
export const API_ORIGIN = "https://api.cloudflare.com";
export const API_BASE = `${API_ORIGIN}/client/v4`;
export const snapshot = snapshotFile as Snapshot;
if (snapshot.contract !== SNAPSHOT_CONTRACT) throw new Error("unsupported operation snapshot version");
const reviewedById = indexOperations(snapshot.operations);

export type State = "supported" | "gated" | "unavailable";
export type Paging =
  | { readonly mode: "none" }
  | { readonly mode: "page" | "cursor" | "token"; readonly sizeKey: string; readonly min: number; readonly max: number };

export interface Operation {
  readonly id: string;
  readonly audience: Audience;
  readonly family: Family;
  readonly privilege: Privilege;
  readonly method: Method;
  /** Path below the API base with `{name}` parts, or a fixed description for other protocols. */
  readonly path: string;
  readonly permission: string | null;
  readonly sdkMethod: string | null;
  readonly state: State;
  readonly stateReason: string | null;
  readonly paging: Paging;
  /** Where the list sits inside `result`, or null when `result` is the list. */
  readonly itemsKey: string | null;
  readonly query: ReadonlySet<string>;
  readonly requiredQuery: readonly string[];
  readonly requestTypes: readonly string[];
  readonly responseTypes: readonly string[];
  readonly mutates: boolean;
  /** How the answer differs from Cloudflare's usual `{ success, errors, messages, result }`. */
  readonly envelope: "v4" | "result_only" | "no_result";
  /** What a list leaves out however far it is read. Whoever takes a missing item for a deleted one has to check this. */
  readonly blindSpot: string | null;
}

const ITEMS_KEY: Readonly<Record<string, string>> = {
  "workers.versions.list": "items",
  "workers.deployments.list": "deployments",
  "r2.buckets.list": "buckets",
};
/** Buckets in another jurisdiction appear only with a header that this version does not send. */
const BLIND_SPOTS: Readonly<Record<string, string>> = { "r2.buckets.list": "default_jurisdiction_only" };
/** Documented arguments that switch off a safety check of the provider or change the shape of its answer. */
export const REFUSED_QUERY: Readonly<Record<string, readonly string[]>> = {
  "workers.deployments.create": ["force"], "workers.scripts.delete": ["force"], "ai.models.list": ["format"],
};
const PAGING_KEYS = new Set(["page", "per_page", "cursor", "prev_cursor", "page_token", "limit"]);
/** Largest page this connector asks for. Where the schema gives no limit it asks for few and reads on. */
const MAX_PAGE = 100;
const UNSTATED_MAX = 10;

function paging(operation: OperationSnapshot): Paging {
  const query = new Map(operation.query.map((parameter) => [parameter.name, parameter]));
  const sizeKey = query.has("per_page") ? "per_page" : "limit";
  const size = query.get(sizeKey);
  const mode = query.has("page_token") ? "token" : query.has("cursor") ? "cursor" : query.has("page") ? "page" : null;
  if (!mode || !size) return { mode: "none" };
  return { mode, sizeKey, min: size.min ?? 1, max: Math.min(MAX_PAGE, size.max ?? UNSTATED_MAX) };
}

function restOperation([id, family, privilege, method, path, permission, sdkMethod]: (typeof REST_ROWS)[number]): Operation {
  const reviewed = reviewedById.get(id);
  if (!reviewed) throw new Error(`no reviewed schema for ${id}`);
  if (reviewed.method !== method || reviewed.path !== path) throw new Error(`the reviewed route differs for ${id}`);
  const mutates = method !== "GET" && privilege !== "S";
  const self = permission === "self verify";
  const [state, stateReason] = ((): readonly [State, string | null] => {
    if (permission === null) return ["unavailable", "The permission is not confirmed."];
    if (!self && !reviewed.permissions.includes(permission)) return ["unavailable", "The schema does not list the permission."];
    if (reviewed.deprecated) return ["unavailable", "Deprecated by the provider."];
    if (mutates) return ["gated", "Changes are off by default."];
    return (HOLDS as Partial<Record<RestOperationId, readonly [State, string]>>)[id] ?? ["supported", null];
  })();
  return {
    id, audience: "rest", family, privilege, method, path, permission, sdkMethod, state, stateReason, mutates,
    paging: method === "GET" ? paging(reviewed) : { mode: "none" },
    itemsKey: ITEMS_KEY[id] ?? null,
    query: new Set(reviewed.query.map((parameter) => parameter.name).filter((name) => !PAGING_KEYS.has(name) && !REFUSED_QUERY[id]?.includes(name))),
    requiredQuery: reviewed.query.filter((parameter) => parameter.required).map((parameter) => parameter.name),
    requestTypes: reviewed.requestTypes,
    responseTypes: reviewed.responseTypes,
    envelope: reviewed.envelope,
    blindSpot: BLIND_SPOTS[id] ?? null,
  };
}

const other = (id: string, audience: Audience, path: string, extra: Partial<Operation>): Operation => ({
  id, audience, path, family: "signal", privilege: "R", method: "POST", permission: null, sdkMethod: null,
  state: "supported", stateReason: null, paging: { mode: "none" }, itemsKey: null, query: new Set(), requiredQuery: [],
  requestTypes: ["application/json"], responseTypes: ["application/json"], mutates: false, envelope: "v4", blindSpot: null, ...extra,
});

/** Protocols that are not in the REST schema (issue #60, "Separate protocols and restrictions"). */
const PROTOCOLS: readonly Operation[] = [
  other("graphql.workers.invocations", "graphql", "/graphql", { permission: "Account Analytics Read" }),
  other("graphql.d1.analytics", "graphql", "/graphql", { permission: "Account Analytics Read" }),
  other("graphql.zones.firewall_events", "graphql", "/graphql", {
    permission: "Account Analytics Read", privilege: "S", state: "gated",
    stateReason: "Security events need an explicit sensitive-view grant and a dataset check.",
  }),
  other("r2.objects.list", "r2-s3", "ListObjectsV2", {
    family: "state", privilege: "S", method: "GET", permission: "Object Read only", requestTypes: [],
    responseTypes: ["application/xml"], paging: { mode: "token", sizeKey: "max-keys", min: 1, max: MAX_PAGE },
  }),
  other("billing.usage.get", "rest", "/accounts/{account_id}/billable/usage", {
    privilege: "S", method: "GET", permission: "Billing Read", requestTypes: [], state: "unavailable",
    stateReason: "Restricted alpha. Access and version are not confirmed.",
  }),
  other("wrangler.release.evidence", "wrangler", "local evidence", {
    family: "release", privilege: "R", method: "GET", permission: "local evidence", requestTypes: [],
  }),
];

export const OPERATIONS: ReadonlyMap<string, Operation> = indexOperations(
  [...REST_ROWS.map(restOperation), ...PROTOCOLS].map((operation) => Object.freeze(operation)),
);

/** Map the exact previously published registry to its existing wire identity. These constants describe one historical
 * registry and must stay fixed when the registry changes. All other registries use the complete fingerprint directly. */
const PUBLISHED_FINGERPRINT = "1416f8e1f0ed46a0fa492cf7c7a4fecf8f1e17fe6bc52351791df9834a474f8b";
const PUBLISHED_IDENTITY = "1526a9317151614b1de1d889ad77473a1c61b4e4ced6fde240a5438027bf2636";

/** Bind the reviewed schemas and the compiled runtime fields used to decide or interpret a request. */
export function registryIdentity(operations: Iterable<Operation>, schemas: readonly OperationSnapshot[]): string {
  const fingerprint = digest({
    api: API_VERSION,
    rows: [...operations].map(({ stateReason: _, query, ...operation }) => ({ ...operation, query: [...query].sort() })),
    schemas,
  });
  return fingerprint === PUBLISHED_FINGERPRINT ? PUBLISHED_IDENTITY : fingerprint;
}

export const REGISTRY_DIGEST = registryIdentity(OPERATIONS.values(), snapshot.operations);
