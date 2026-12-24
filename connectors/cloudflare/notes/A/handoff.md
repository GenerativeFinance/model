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

## How a change works

Answer to session B's first request. This breaks callers of `gateway.mutate`.

1. A `PlanPort` returns the stored plan. `invoke` checks it against `planDigest` and gives it to the policy (`request.plan`)
   and to the handler (`scope.plan`).
2. The handler reads the present state in the same call and passes its digest: `mutate(id, { target, body, observedDigest })`.
   Without a read since the last change the answer is `state_not_read`.
3. Directly before sending, `PolicyPort.beforeChange(context, decision, { operationId, target, observedDigest, bodyDigest })`
   compares that digest with the plan. Anything but `true` refuses with `source_changed`. A policy without the method cannot
   allow changes.

The connector cannot know that the digest describes the state that was read. Sessions B and D have to use the same digest
rule (`stateDigest` in `plans/plan.ts`).

## Peer branches, merged in a throwaway worktree

At `cf/b-policy` `8d60734`, `cf/c-discovery` `acbfc20`, `cf/d-operations` `06e1179`, `cf/e-monitoring` `6fdcb78`,
`cf/f-integration` `5a411fd`: no file conflicts. Own tests of A, C, D and E pass. The type check has 4 errors and 45 test
lines fail in B and F, because these two still use the contracts of `fee030e`.

| Session | What still has to happen |
| --- | --- |
| B | Implement `beforeChange`. `tests/B/connector.test.ts`: add `plan`, and expect cleaned text instead of `output_invalid` |
| C | Its reader can take `scope.gateway.list` with `limit: 100` |
| D | Provide `PlanPort`. Handlers for `cf_plan`, `cf_validate`, `cf_apply`, `cf_deploy`, `cf_rollback`, `cf_job` |
| E | Nothing found. Its tests pass in the merged tree |
| F | `tests/F/integration/a-core.test.ts`: read first, then pass `observedDigest`, and supply a `PlanPort`. Accept `account.id` on `GET /zones` (documented in the pinned schema) |

Answers to session B's other points:

- `zones.list` needs `Zone Zone Read`. That is the name in issue 60 (row `GET /zones`) and in the pinned schema. `Zone Read`
  is the name for `GET /zones/{zone_id}`.
- Worker routes, R2 buckets, KV namespaces, Access applications and Access policies now have a `summary`, taken from the list
  operation and its permission.
- Characters that hide or reorder text become U+FFFD before the redactor sees them.

`tests/A/peers.test.ts` compares the registers of C and F with ours (no difference) and runs `invoke` against F's
simulator. It is skipped, not passed, where that code is absent.

## Next

1. Repeat the merge when a peer branch changes, and run one approved change through B's ledger, D's handler and F's simulator.
2. Run `npm run registry:drift -- <clone>` against a newer `cloudflare/api-schemas`.
3. Human decision, asked by session D (pull request 94): may one approval cover a release of several Workers? The contract
   allows either, because `ApprovalSubject` holds the plan digest and no resource. The text of issue 59 fits one Worker per
   call: `cf_deploy` takes one bundle and returns one version, and an `H` approval is bound to one target. Until it is decided,
   use one Worker and one approval per `cf_deploy`.
4. Human decision, asked by session D: new rows in the matrix of issue 60 for a first Worker deployment, a Durable Object
   lifecycle deployment, and changing or removing a queue consumer or custom domain. They stay refused until then.
5. Human decisions: the open questions in `architecture/gefi-mapping.md`, and the review of `workers.telemetry.query`.
