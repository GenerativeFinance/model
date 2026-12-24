# Session A handoff

## Interfaces for the other sessions

Import from the package root, or from `contracts/v1/index.ts` inside the package. Report a problem in the pull request;
do not copy or fork a contract.

| Session | Implements | Notes |
| --- | --- | --- |
| B | `PolicyPort`, `JournalPort`, `RedactorPort`, `BudgetPort`, `ReplayPort`, `CredentialPort` | An approval is bound with `approvalSubjectDigest`. `isCurrent` is asked before every provider request |
| C, D, E | `ToolHandlers` (one function per tool) | Use `scope.gateway` only. `scope.find` turns provider identifiers into handles, `scope.slice` pages local data |
| F | `TransportPort` with `integration: "mock"` | Requests have the real Cloudflare method, URL and body. A tool call is `{ tool, input }`, like MCP `tools/call` |

## State

- Done: package, contracts, registry, drift detection, `invoke`, gateway, five adapters, GeFi mapping.
- Next: failure tests for the transport and every adapter, architecture documents, benchmarks, peer integration.

Only mocks were used. No live call, credential, deployment or qualification.
