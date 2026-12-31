/** Map the model repository's ToolRequest and ToolResult contracts without importing controller code. */
import { canonical, digest, plainCopy, sha256 } from "./canonical.ts";
import type { Json } from "./canonical.ts";
import type { Result } from "./envelope.ts";
import { ConnectorError } from "./errors.ts";
import type { ErrorCode, Reason } from "./errors.ts";
import { isToolName, TOOLS } from "./tools.ts";
import type { ToolName } from "./tools.ts";

export const GEFI_REQUEST = "gefi.model.tool-request.v1";
export const GEFI_RESULT = "gefi.model.tool-result.v1";
/** Legacy version used by standalone hosts. The Python controller uses its namespaced spelling. */
export const GEFI_TOOL_VERSION = "1";
export const GEFI_CONTROLLER_TOOL_VERSION = "cloudflare.v1";

export type GefiStatus = "succeeded" | "failed" | "refused" | "timed_out" | "cancelled" | "unavailable";
/**
 * `unavailable` invites the controller to try again, so an unknown effect must never map to it. A partial answer is not
 * a success for the controller either; its data stays readable in `output`.
 */
export const GEFI_STATUS: Readonly<Record<ErrorCode, GefiStatus>> = {
  invalid: "refused", denied: "refused", stale: "refused", conflict: "refused", unavailable: "unavailable",
  rate_limited: "unavailable", partial: "failed", timeout: "timed_out", unknown_effect: "failed", internal: "failed",
};

const isRecord = (value: Json | undefined): value is Readonly<Record<string, Json>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

export interface GefiRequestRules {
  /** Names of controller capabilities that may use this connector. */
  readonly capabilities: ReadonlySet<string>;
  /** The host's lease for the task. A request from an older lease is refused. */
  readonly fencingToken: number;
  readonly principal: string;
  readonly nowMs: number;
}
/**
 * Take the connector call out of an approved controller request. Identity is only compared with the host's: the
 * document claims it and does not prove it. Changing tools are refused, because the controller's request has no approval.
 */
export function callFromGefi(document: unknown, rules: GefiRequestRules): { readonly tool: ToolName; readonly input: Readonly<Record<string, Json>>; readonly requestDigest: string } {
  let request: Json;
  let requestDigest: string;
  try {
    request = plainCopy(document);
    requestDigest = digest(request);
  } catch (error) {
    throw new ConnectorError("request_malformed", { cause: error });
  }
  if (!isRecord(request) || request["contract"] !== GEFI_REQUEST) throw new ConnectorError("unsupported_version");
  const { tool, tool_version: version, capability, principal, arguments: input } = request;
  if (version !== GEFI_TOOL_VERSION && version !== GEFI_CONTROLLER_TOOL_VERSION) throw new ConnectorError("unsupported_version");
  if (!isToolName(tool)) throw new ConnectorError("unknown_tool");
  if (typeof capability !== "string" || !rules.capabilities.has(capability)) throw new ConnectorError("capability_missing");
  const required = tool === "cf_plan" || tool === "cf_validate" || tool === "cf_incident" ? "infra_plan" : "infra_read";
  if (version === GEFI_CONTROLLER_TOOL_VERSION && capability !== required) throw new ConnectorError("capability_missing");
  if (!isRecord(principal) || principal["id"] !== rules.principal) throw new ConnectorError("context_untrusted");
  if (request["fencing_token"] !== rules.fencingToken) throw new ConnectorError("context_expired");
  const [issued, expires] = [request["issued_at"], request["expires_at"]].map((at) => (typeof at === "string" ? Date.parse(at) : Number.NaN));
  if (!(issued! <= rules.nowMs && rules.nowMs < expires!)) throw new ConnectorError("context_expired");
  const paths = [request["read_paths"], request["write_paths"]];
  if (paths.some((each) => each !== undefined && (!Array.isArray(each) || each.length !== 0)) || !isRecord(input)) {
    throw new ConnectorError("request_malformed");
  }
  if (TOOLS[tool].mutates || (tool === "cf_job" && input["action"] === "stop") || (tool === "cf_incident" && input["mode"] === "submit")) {
    throw new ConnectorError("approval_required");
  }
  if (input["version"] !== 1) throw new ConnectorError("unsupported_version");
  if (!TOOLS[tool].input.safeParse(input).success) throw new ConnectorError("request_malformed");
  return { tool, input, requestDigest };
}

export interface GefiResultFacts {
  readonly requestId: string;
  readonly requestDigest: string;
  readonly startedAt: string;
  readonly finishedAt: string;
  readonly wallMs: number;
}
/** The controller refuses a larger inline document. */
const MAX_OUTPUT_BYTES = 256 * 1024;

/** The controller's result document. `integration` is carried over, so a mock can never look like more than a mock. */
export function resultToGefi(result: Result, facts: GefiResultFacts): Json {
  const text = canonical(result);
  const bytes = Buffer.byteLength(text);
  const inline = bytes <= MAX_OUTPUT_BYTES;
  const resultDigest = sha256(text);
  let status: GefiStatus = "succeeded";
  let failure: Json = null;
  if (result.status === "error") {
    const { code, reason, message, retryable } = result.error;
    status = reason === "cancelled" ? "cancelled" : GEFI_STATUS[code];
    failure = { code: reason, message, retryable: retryable && status === "unavailable" };
  } else if (result.status === "partial") {
    status = GEFI_STATUS.partial;
    failure = { code: "coverage_incomplete" satisfies Reason, message: "Some of the data could not be read.", retryable: false };
  }
  return {
    contract: GEFI_RESULT, request_id: facts.requestId, request_digest: facts.requestDigest, status, failure, exit_code: null,
    output: inline ? (JSON.parse(text) as Json) : { audit_id: result.auditId, result_digest: resultDigest },
    truncated: !inline,
    artifacts: [{ media_type: "application/json", name: "cloudflare-result.json", sha256: resultDigest, size_bytes: bytes }],
    evidence: [],
    usage: {
      cost_microusd: null, cpu_ms: null, model_tokens: null, output_bytes: bytes, peak_memory_mb: null, wall_ms: facts.wallMs,
    },
    integration: result.integration === "live" ? "integrated" : "mock", started_at: facts.startedAt, finished_at: facts.finishedAt,
  };
}
