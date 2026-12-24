# Session A handoff

Only mocks were used. No live call, credential, deployment or qualification.

## Interfaces for the other sessions

Import from the package root, or from `contracts/v1/index.ts` inside the package. Report a problem in pull request 91; do
not copy or fork a contract.

| Session | Implements | Notes |
| --- | --- | --- |
| B | `PolicyPort`, `JournalPort`, `RedactorPort`, `BudgetPort`, `ReplayPort`, `CredentialPort` | An approval is bound with `approvalSubjectDigest`. `isCurrent` is asked before every provider request |
| C, D, E | `ToolHandlers`, one function per tool | Use `scope.gateway` only. `scope.find` turns provider identifiers into handles, `scope.slice` pages local data |
| F | `TransportPort` with `integration: "mock"` | Requests have the real Cloudflare method, URL and body. A tool call is `{ tool, input }`, like MCP `tools/call` |

`testing.ts` has the common fixture and in-memory versions of every port.

## Peer branches, merged in a throwaway worktree

At `cf/b-policy` `19b213c`, `cf/c-discovery` `5478f53`, `cf/d-operations` `06e1179`, `cf/f-integration` `62c806d`: no
file conflicts, the merged tree type-checks and builds, and every session's own tests pass. The branches were written
before these contracts existed, so they run side by side. They are **not yet connected through `invoke`**.

| Session | What still has to happen |
| --- | --- |
| B | `policy/gate.ts` has its own `invoke`, request and context. Its ledger can back `PolicyPort`, `BudgetPort`, `ReplayPort` and `JournalPort` |
| C | `inventory/ports.ts` marks its ports as provisional. Its reader can take `scope.gateway.list` with `limit: 100` |
| D | `release/engine.ts` uses its own provider and approval types. Handlers for `cf_plan`, `cf_validate`, `cf_apply`, `cf_deploy`, `cf_rollback`, `cf_job` are missing |
| E | No branch seen yet |
| F | The simulator should accept `account.id` on `GET /zones` (documented in the pinned schema). The MCP server uses a test stand-in instead of `createConnector` |

`tests/A/peers.test.ts` compares the registers of C and F with ours (no difference) and runs `invoke` against F's
simulator. It is skipped, not passed, where that code is absent.

## Next

1. Repeat the merge when a peer branch changes, and connect `invoke` to B's ledger once it implements the ports.
2. Run `npm run registry:drift -- <clone>` against a newer `cloudflare/api-schemas`.
3. Human decisions: the open questions in `architecture/gefi-mapping.md`, and the review of `workers.telemetry.query`.
