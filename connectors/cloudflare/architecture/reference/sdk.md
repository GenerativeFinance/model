<!-- Written by `npm run generate`. Do not edit. -->

# TypeScript SDK

Install the package from this repository; it is private and not published. Node >=22.18.0 <25.

## Start a client

```ts
/** Starts a client and reads one Worker. `tests/A/reference.test.ts` runs this file, and the SDK guide shows it. */
import { randomUUID } from "node:crypto";
import { createConnector, RemoteReads } from "@generativefinance/cloudflare-connector";
import type { CanaryConfig, CanaryLedger, HostContext, NetworkPort, Ports, Result } from "@generativefinance/cloudflare-connector";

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
```

A call never throws for a refusal. It returns `status`: `ok`, `partial` (look at `coverage.gaps`) or `error` (look at
`error.reason`).

## Read-only canary

1. Copy `architecture/canary.template.json` outside the repository. It is off and names no account.
2. A person fills in the account, the zones, the operations and an authorization of at most 24 hours, and sets `enabled`.
3. The host passes the transport as in `canary` above. `httpsNetwork()` is the only code here that opens a connection.
4. The real network needs a ledger that outlives the process. `SqliteCanaryLedger` from the package path `./canary-store`
   keeps one in a local file:

```ts
const ledger = new SqliteCanaryLedger(path);
ledger.open(config, "live", (authorization, configDigest) => approvals.confirms(authorization.ref, configDigest));
```

   `approvals` stands for the host's own authority. A reference in a file proves nothing.
5. Run `preflight`. It sends nothing, and lists the operations that could be sent, those that could not, and what is left.
6. Keep `remote.evidence`. It holds no identifiers, and `qualifies` is always `false`.

A canary cannot change anything. It stops for good after an HTTP 401 or a redirect, and gives up an operation after a 403.

**The count belongs to the authorization.** Every request is reserved before it is sent, retries and pages too, over all
clients and processes and after a restart. A request that was interrupted stays `unresolved` and counts. An edited
configuration under the same reference is refused, so it needs a new authorization. If the ledger is missing, full, locked
or changed by hand, nothing is sent. `ledger.revoke(ref)` ends a canary early.

**A person has to decide** about the account and the operations, about every new authorization, and about what to do after
a canary stopped. Do not delete or restore the file while its authorization is valid: that would give requests back. The
file belongs to one user and serves one machine. Two machines need two authorizations.

## Changes

They stay off until a host enables single operations, and run only against a mock. A plan with steps allows exactly its
steps: see [change-contract.md](../change-contract.md).

## Find out why a call is refused

`diagnose(config, ports)` names the missing ports of each tool and the reason for each operation that is off.
`explain({ kind, view }, config, ports)` does it for one read. Both only look; they call no port and send nothing.

## Entry points

| Import | What it holds |
| --- | --- |
| `@generativefinance/cloudflare-connector` | The connector and all contracts |
| `…/contracts` | Contracts only, without the Cloudflare SDK |
| `…/schemas/<name>.json` | JSON Schemas, such as `cf_list.input.json` and `manifest.json` |
| `…/operations.json` | The reviewed provider operations |
| `…/testing` | Fixtures and in-memory ports |

## Tools

| Tool | Purpose | Privileges | Changes |
| --- | --- | --- | --- |
| `cf_capabilities` | List the accounts and zones assigned to the caller. | R | no |
| `cf_verify_identity` | Check that the current principal's credential is active. | S | no |
| `cf_list` | List assigned resources of one kind. | R | no |
| `cf_search` | Search the permitted local index by literal prefix. | R | no |
| `cf_inspect` | Read one resource's details and dependencies. | R, S | no |
| `cf_worker_source` | Compare deployed Worker source with an approved revision. Never returns the source. | S | no |
| `cf_metrics` | Aggregate one metric over a time window. | R | no |
| `cf_events` | Read sanitized events for one resource. | S | no |
| `cf_cost` | Attribute usage and spend for one account. | S | no |
| `cf_health` | Evaluate one registered health check. | R | no |
| `cf_assess` | Compare a stored snapshot with a rule set. | S | no |
| `cf_plan` | Propose a change. Nothing is changed. | P | no |
| `cf_validate` | Check a plan for drift and impact. | P | no |
| `cf_apply` | Carry out one approved plan. Refuses deploy and rollback plans. | D, H, X | yes |
| `cf_deploy` | Release one exact Worker bundle. | D, H | yes |
| `cf_rollback` | Restore a version that is known to be compatible. | H | yes |
| `cf_job` | Read a job's state, or stop its remaining steps. | R, H | no |
| `cf_incident` | Draft an engineering incident, or submit an approved draft. | P, H | no |

## Commands

| Command | What it does |
| --- | --- |
| `npm run check` | Types, generated files, all tests, build. CI runs this |
| `npm run test:clients` | Session F's Python client tests against the build |
| `npm run generate` | Schemas and this reference |
| `npm run registry:drift -- <clone of cloudflare/api-schemas> [revision]` | Compare the registry with a newer schema |
