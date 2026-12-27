/** Public API of the connector. Everything else is internal and may change without notice. */
export * from "./contracts/v1/index.ts";
export { createConnector, MAX_REQUEST_BYTES } from "./transport/invoke.ts";
export type { ConnectorConfig, Invoke } from "./transport/invoke.ts";
export { diagnose, explain } from "./transport/diagnose.ts";
export type { Diagnosis, OperationReport, ToolReport } from "./transport/diagnose.ts";
export { preflight } from "./transport/preflight.ts";
export type { Preflight, PreflightFinding } from "./transport/preflight.ts";
export { RateAccountant } from "./transport/ratelimit.ts";
export { CanaryConfig, ELIGIBLE, httpsNetwork, RemoteReads } from "./transport/remote.ts";
export type { CanaryEvidence, NetworkPort } from "./transport/remote.ts";
export type { CanaryKey, CanaryLedger, CanaryRequest, CanaryResult, CanaryUsage } from "./transport/canary.ts";
export { timestamp } from "./transport/clock.ts";
export { API_VERSION, OPERATIONS, REGISTRY_DIGEST } from "./registry/registry.ts";
export type { Operation, State } from "./registry/registry.ts";
export { refsOf, tupleOf } from "./registry/tuples.ts";
export { findDrift, quarantined } from "./registry/drift.ts";
export { inventoryPart } from "./registry/inventory.ts";

import { createConnector } from "./transport/invoke.ts";
import type { Invoke } from "./transport/invoke.ts";

/** The default connector. Without ports it refuses every call. */
export const invoke: Invoke = createConnector().invoke;
