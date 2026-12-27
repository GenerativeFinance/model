/** Starts a client and reads one Worker. `tests/A/reference.test.ts` runs this file, and the SDK guide shows it. */
import { randomUUID } from "node:crypto";
import { createConnector, RemoteReads } from "../index.ts";
import type { CanaryConfig, CanaryLedger, HostContext, NetworkPort, Ports, Result } from "../index.ts";

export interface Host {
  /** From the host's own login, never from a model. */
  readonly context: HostContext;
  /** Policy, budget, journal, credentials and the other ports. */
  readonly ports: Ports;
}

/** Offline: the host's ports hold a mock transport. */
export const offline = ({ context, ports }: Host, ref: string): Promise<Result> =>
  createConnector().invoke(context, { tool: "cf_inspect", input: { version: 1, requestId: randomUUID(), profile: "demo-dev", env: "dev", deadlineMs: 10_000, ref, view: "summary" } }, ports);

/**
 * Read-only canary. It needs the configuration that a person authorized, and the transport in both places: as the
 * connector's `remote` and as the call's `transport`. The real network also needs a ledger that outlives the process. With the template as it is, every call ends with `remote_disabled`.
 */
export function canary({ context, ports }: Host, config: CanaryConfig, network: NetworkPort, ledger?: CanaryLedger) {
  const remote = new RemoteReads(config, network, undefined, ledger);
  const connector = createConnector({ remote });
  const read = (tool: string, input: object) => connector.invoke(context, { tool, input }, { ...ports, transport: remote });
  return { read, evidence: () => remote.evidence };
}
