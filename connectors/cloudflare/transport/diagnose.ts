/**
 * Why would a call be refused? For the developer of a host: it looks at the configuration, calls no port, sends nothing
 * and holds no identifier. `invoke` does not use it, so a mistake here can mislead but never permit anything.
 */
import { ConnectorError } from "../contracts/v1/errors.ts";
import type { Reason } from "../contracts/v1/errors.ts";
import type { Ports } from "../contracts/v1/ports.ts";
import { TOOL_NAMES, TOOLS } from "../contracts/v1/tools.ts";
import type { Kind, ToolName, View } from "../contracts/v1/tools.ts";
import { OPERATIONS } from "../registry/registry.ts";
import { INSPECT, LIST } from "../registry/tuples.ts";
import type { Tuple } from "../registry/tuples.ts";
import { BUILT_IN } from "./handlers.ts";
import type { ConnectorConfig } from "./invoke.ts";

type PortName = Exclude<keyof Ports, "handlers">;
export interface OperationReport {
  readonly id: string;
  readonly usable: boolean;
  /** The refusal that a call would get. */
  readonly refusal: Reason | null;
  /** For a person, and only from our own register. */
  readonly why: string | null;
}
export interface ToolReport {
  readonly tool: ToolName;
  readonly ready: boolean;
  readonly missing: readonly (PortName | "handler" | "policy.beforeChange")[];
  /** Set when the transport can never serve this tool. */
  readonly refusal: Reason | null;
}
export interface Diagnosis {
  readonly contract: "gefi.cloudflare.diagnosis.v1";
  readonly integration: "none" | "mock" | "live";
  readonly tools: readonly ToolReport[];
  readonly operations: readonly OperationReport[];
}

const ALWAYS = ["policy", "journal", "redactor", "budget"] as const satisfies readonly PortName[];
/** Tools that answer from the host's own data. */
const LOCAL: ReadonlySet<ToolName> = new Set<ToolName>(["cf_capabilities", "cf_plan", "cf_validate", "cf_assess", "cf_cost", "cf_incident"]);
const PLANNED: ReadonlySet<ToolName> = new Set<ToolName>(TOOL_NAMES.filter((name) => "planDigest" in ((TOOLS[name].input as { shape?: object }).shape ?? {})));

function operationReport(id: string, { enabledOperations = [], quarantined, remote }: ConnectorConfig, ports: Ports): OperationReport {
  const operation = OPERATIONS.get(id);
  const no = (refusal: Reason, why: string): OperationReport => ({ id, usable: false, refusal, why });
  if (!operation) return no("unsupported_operation", "There is no reviewed operation with this name.");
  if (quarantined?.has(id)) return no("operation_quarantined", "The published schema changed since the review.");
  if (operation.state === "unavailable") return no("operation_disabled", operation.stateReason ?? "Unavailable.");
  if (operation.state === "gated" && !enabledOperations.includes(id)) return no("operation_disabled", `${operation.stateReason ?? "Gated."} Name it in \`enabledOperations\`.`);
  if (operation.audience === "wrangler") return ports.releaseEvidence ? { id, usable: true, refusal: null, why: null } : no("dependency_missing", "The port `releaseEvidence` is missing.");
  const { transport } = ports;
  if (!transport || !ports.credentials) return no("dependency_missing", `The port \`${transport ? "credentials" : "transport"}\` is missing.`);
  if (transport.integration !== "mock" && (transport !== remote || operation.mutates)) return no("remote_disabled", "Only the configured `remote` transport may leave the machine, and it only reads.");
  const refusal = remote && transport === remote ? remote.refusal(id) : null;
  return refusal ? no(refusal, "The canary configuration does not allow it now.") : { id, usable: true, refusal: null, why: null };
}

export function diagnose(config: ConnectorConfig, ports: Ports): Diagnosis {
  const { transport } = ports;
  const tools = TOOL_NAMES.map((tool): ToolReport => {
    const { mutates } = TOOLS[tool];
    const needs: readonly PortName[] = [
      ...ALWAYS, ...(LOCAL.has(tool) ? [] : (["transport", "credentials"] as const)), ...(mutates ? (["replay"] as const) : []), ...(PLANNED.has(tool) ? (["plans"] as const) : []),
    ];
    const missing = [
      ...needs.filter((name) => !ports[name]), ...(ports.handlers?.[tool] ?? BUILT_IN[tool] ? [] : (["handler"] as const)),
      ...(mutates && ports.policy && !ports.policy.beforeChange ? (["policy.beforeChange"] as const) : []),
    ];
    const away = transport !== undefined && (transport.integration !== "mock" && transport !== config.remote || (transport === config.remote && mutates));
    return { tool, ready: missing.length === 0 && !away, missing, refusal: away ? "remote_disabled" : null };
  });
  return {
    contract: "gefi.cloudflare.diagnosis.v1", integration: transport?.integration ?? "none", tools,
    operations: [...OPERATIONS.keys()].map((id) => operationReport(id, config, ports)),
  };
}

/** The same for one read: which operations it takes and what stands in its way. */
export function explain(
  read: { readonly kind: Kind; readonly view?: View }, config: ConnectorConfig, ports: Ports,
): { readonly privilege: Tuple["privilege"]; readonly operations: readonly OperationReport[] } {
  const tuple = read.view === undefined ? LIST[read.kind] : INSPECT[read.kind]?.[read.view];
  if (!tuple) throw new ConnectorError("unsupported_operation");
  return { privilege: tuple.privilege, operations: tuple.operations.map((id) => operationReport(id, config, ports)) };
}
