# Session A handoff

Only mocks were used. No live call, credential, deployment or qualification.

## Connector core efficiency pass

Refs #59, #60, #61 and #118. The [efficiency report](../../architecture/core-efficiency.md) records the
repeatable offline benchmarks, version and pagination regressions, new operation identity and upgrade
behavior. The Python MCP partial-result projection remains with Session F in PR #293. No host approval,
provider entitlement or real canary evidence was exercised.

## Canary core follow-up

The [read-only readiness report](../../architecture/canary-readiness.md) records the current OpenAPI and documentation
comparison, startup-lock reproduction, offline stress command and reservation benchmark. The stricter request checks
apply at network dispatch while the host owns account and resource admission. Truncated replies retain an interrupted
receipt and a call that exceeds its deadline during the ledger transaction cannot start transport. A host approval check,
a named development account and independent review remain prerequisites to a separately authorized canary.

## Cloudflare core follow-up in PR #241

Refs #58, #59, #60, #61, #118 and #161. The earlier work landed from `codex/cloudflare-core`.
The [capability audit](../../architecture/capability-audit.md) records the reviewed source revisions, public Containers
permission change, disabled routes, concurrency and pagination behavior, and benchmark commands. The exact shared
500-request test remains in place. The new startup control waits for the worker to report a retry after a held exclusive
lock, then requires a settled request. A canary still needs the host's own approved ledger binding and an independent
operator decision before use.

## Wave 7, state on 2026-12-27

Branch `cf/w7-a-qualification`.

| Package | Issues | State |
| --- | --- | --- |
| Specialist runtime | #10, #22, #39, #117 | Every run is bound to its request, model, tools and evaluations before a model sees text. Narrower limits for one request, at most two repeats after a broken runtime. 18 rehearsed scenarios in `eval/routes/specialist-examples.json` |
| Financial questions | #22, #39 | A question that disagrees with its scope or its amounts gets a question back. 110 synthetic cases on six evaluated calculations of the product. Text is read as a person sees it |
| Local models | #7, #10, #25 | `inference hardware`, `diagnose` and `capabilities`, and `profiles/apple-silicon-benchmark.md`. Nothing is qualified: no Mac, no approved model, no weights |
| Cloudflare transport | #59, #60, #61, #118 | Wrong totals, shared rate limits, 206 answers, damaged canary ledger, killed processes, expiry in the middle of a run. The transport stays off |
| Experiments | #117, #47 | `gefi.model.routing-experiment.v1`: routes by domain and specialist, with separate digests for results and measurements |

What stands between each path and real use:

| Path | Runs today | Missing |
| --- | --- | --- |
| Eight specialists in `profiles/specialists.json` | Rehearsal with scripted sessions | Independent evaluations of each binding, a qualified model profile |
| `llama_cpp`, `mlx` | Tiny scripted models on Linux | An approved profile: model rights, weights, an observed Mac |
| `dispatch`, `finance` | Rules, letter groups, words, cascades | Cases by another author; embeddings and chat models are `unavailable` |
| Capacity and fleet | Simulation with declared assumptions | A measurement, then a decision about more than one host |
| `RemoteReads` | Mock network only | The points in `architecture/canary-checklist.md` |

Behaviour that changed for callers:

- A list whose total is lower than its number of items is read to the end and gives `source_changed`. It used to end early as complete.
- When Cloudflare says how many requests are left, all calls of one credential share that number. `Retry-After` counts for an hour at most.
- A canary ledger of the earlier file format is refused with `dependency_failed`. None was used live.
- The finance route and plan have a field `conflicts`. With a conflict nothing is proposed.

Human decisions, new:

1. Approve, change or decline `architecture/canary-checklist.md`. Which approval of the host confirms a canary is still open.
2. Name an Apple Silicon Mac and the person who operates it, and decide on the rights of one model.
3. Name an author other than session A for blinded financial questions, first for the five specialists where the rule refuses too often.

For the other sessions:

- **F**: the runtime contract and its fixtures are described in `src/gefi_model/adapters/inference/README.md`.
- **E**: `eval/routes/routing-experiment-example.json` has three arms in the record format that you already import. The summary of
  `routing-evidence.v1` still ignores runs without a memory peak, so that old records stay readable. The experiment gives null there.
- **B**: `tests/isolation/test_publish.py`, the case with twenty-five rounds, leaves a lock file under load. On `main` 4c9f476 it failed in
  8 of 48 runs with a busy machine, and in 0 of 12 with an idle one.

Continue here: typing mistakes still cause wrong proposals (`eval/routes/README.md`), and the canary needs the host's own check of the approval.

## Wave 6, state on 2026-12-27

Branch `cf/w6-a-specialist-runtime`, draft pull request 128.

| Work | State |
| --- | --- |
| Proposed reads | `registry/proposals.ts` and `registry/operations/proposals.v1.json`: Worker preview address, managed and custom bucket domains, bucket CORS. Reviewed rows with their open questions. Not registered, so no tool can call them |
| Canary preflight | `preflight` in `transport/preflight.ts` lists what a canary still lacks. It sends nothing. The transport stays off |
| Canary limits (#118) | The count belongs to the authorization: `transport/canary.ts` is the interface, `./canary-store` keeps it in a local SQLite file for all processes of one machine. The real network is refused without it. A person still has to authorize any live canary |
| Cursors | A cursor that is not valid costs no provider request, also for lists that we page ourselves |
| Schema check | The drift command also compares the proposals. No drift from `cloudflare/api-schemas` `194ec6f` |
| Specialist runtime | `src/gefi_model/routing/`: one runtime for eight areas. See `src/gefi_model/adapters/inference/README.md` |
| Routing evidence | `gefi.model.routing-evidence.v1`, read by session E's comparison in a test. No second decision engine |
| Capacity | Turns for projects, rest for failing workers, waiting time, context allocation. Simulated only |

Session B reviewed `25383cc`. Its five findings are fixed on this branch, each with a test, and so are three
of session F on `82ef7ee`.

Human decisions, new:

1. Which permission covers the bucket domain and CORS reads. The schema names an internal scope or none, and the documented
   `Workers R2 Storage Read` also opens the objects.
2. Whether the preview address gets a reviewed row. Cloudflare marks that call as legacy.

For the other sessions:

- **E**: an evaluation receipt needs `verdict`, `binding_digest` and `profile_digests`. Your `EvaluationNeed` has them since #135.
- **B**: `SqliteCanaryLedger.open` takes the host's own check of the approval as a function. Which of your approvals confirms a
  canary is open.
- **F**: `CanaryRequest` has a `reservation` and the outcome `unresolved`, and `CanaryEvidence` has `request_limit`.
- **E**: a cost that nobody measured is null. Your comparison then says over budget, which is right.

## Wave 5, state on 2026-12-26

Branch `cf/w5-a-intelligent-runtime`, pull request 112.

| Work | State |
| --- | --- |
| Views | Seven more kinds have a `summary`: Worker domain, Durable Object namespace, Vectorize index, AI gateway, Workflow, Gateway rule, API operation. Registrations and containers stay out: no confirmed permission. 39 combinations |
| Drift | Types and values of query and path arguments are part of the snapshot. A test changes every reviewed fact of every operation and expects a finding |
| Request allowlist | The canary transport accepts only reviewed query arguments, each once, a reviewed page size and the pinned API version. An encoded slash or percent is refused. Object storage is refused on another account's host |
| Contracts | `contracts/v1/evidence.ts`: `source-revision`, `inventory-coverage`, `deployment-evidence`, with `compareRevisions`, `absence` and `serves`. `registry/inventory.ts` turns a list's coverage into a part |
| Versions | `readable` and `compareManifests` in `contracts/v1/versions.ts` |
| Diagnostics | `diagnose` and `explain` say what a host is missing. Package entries `./contracts`, `./schemas/*.json`, `./operations.json` |
| Settings that change shape | A field that became a structure gives the gap `provider_field_changed`. It used to be dropped without a word |

Merged for a check only with pull request 108 `59f86c3` and the wave 5 branches of B `b31b316`, C `435a385`, D `8173ea3`, E `f1bcd48`
and F `a5a294b`, this branch at `e0e104a`: no conflicts, no type errors, Python 2781 passed and 165 skipped, connector 1463 passed and
11 skipped, nothing failed. An earlier check found three queue tests of session F that failed with session D's branch. They pass now.

Human decisions, new: may the preview address of a Worker get a reviewed row (`registry/unregistered.ts`)? The older ones are below.

Continue here: repeat the merge check when a peer pushes, then compare with a newer `cloudflare/api-schemas`.

For the other sessions:

- **F**: `docs/reference/tools.md` was generated on this branch with your agreement. Two rows changed.
- **C**: `InventoryCoverage` is the form for passing coverage on. It is narrower than your `CoverageCell`, and nothing in your path has to change.
- **B, C**: the four reads for posture rules are listed in `registry/unregistered.ts` with what the schema says. Three have no published
  permission. The preview address of a Worker has one, and needs a person to review the row.
- **D, E**: `DeploymentEvidence.state_digest` is `servingDigest`, the digest that plans use. It is null for fractions of a percent.

## Wave 4, state on 2026-12-25

| Work | State |
| --- | --- |
| Shared change contract | `plan.v2` of sessions B and D, as schemas and rules in `contracts/v1/change.ts`. See `architecture/change-contract.md` |
| Release steps | The connector checks each change against the plan, after policy. Runs through B's policy, D's engine and F's simulator in a merge |
| Provider mapping | 85 rows compared again with the published schema and SDK, no drift. Answers in `notes/A/provider-review.md`, register in `architecture/reference/compatibility.md` |
| Read-only transport | Off by default, tested with mock answers and a synthetic token. No live request was sent: `not_run` |
| Reference | `npm run generate` writes `architecture/reference/`. `npm run check` fails when it is old |

Merged for a check only with `cf/w4-b-step-authorization` `daa1b37`, `cf/w4-c-resource-provenance` `5f1b492`, `cf/w4-d-lifecycle`
`498b273` and `cf/w4-f-system-qualification` `6bb9b90`: no conflicts. One test and one type check fail there, and fail in the same
way without this branch: `cf_job` after a half-applied setting (`tests/F/integration/journeys.test.ts`), and `mcp/compose.ts` line 31.

Behaviour that changed for callers:

- After a refusal by policy, scope or provider (401, 403) nothing more is sent in the same call.
- One call makes at most six retries over all its requests.
- `r2.buckets.list` shows only the default jurisdiction. A bucket that it lacks gives `coverage_incomplete`, no longer
  `provider_not_found`. Buckets are never reported as deleted because of this list.
- `force` is refused for deployments and Worker deletion, and `format` for the model list.
- An upload with `migrations`, `exports` or a binding inherited from a named version is refused.
- The journal's outcome record can hold the provider's status and error numbers, and every change that was sent.
- `PlanPort.get` gets the tool's name as a third argument.
- The gateway copies path, query and body once, when a handler calls it. A body that is not JSON gives `request_malformed`.
- Session B's policy reads uploads back from their bytes. Tell session B before `transport/providers/multipart.ts` changes its format.

Human decisions:

1. Who authorizes a canary, for which account and operations. The template is `architecture/canary.template.json`.
2. Whether the operations in `registry/unregistered.ts` get a reviewed row.
3. When to move from the eight Worker operations that Cloudflare marks as legacy. They still work.
4. Making the CI job of pull request 100 a required check.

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

At `cf/b-policy` `8de698c`, `cf/c-discovery` `7396210`, `cf/d-operations` `dc2adbb`, `cf/e-monitoring` `db6d11d`,
`cf/f-integration` `45e0c00`: no file conflicts, no type errors, and every session's own tests pass.

| Session | What still has to happen |
| --- | --- |
| B | Policy, budget, journal, replay and `beforeChange` are in place. It reads another plan format than session D writes (below) |
| C | Its reader can take `scope.gateway.list` with `limit: 100` |
| D | Provide `PlanPort`. Handlers for `cf_plan`, `cf_validate`, `cf_apply`, `cf_deploy`, `cf_rollback`, `cf_job` |
| E | Nothing found |
| F | Nothing found |

**Plan format.** B reads `gefi.cloudflare.plan.v1` (one resource, one operation), D writes `gefi.cloudflare.change-plan.d1`
(several changes). The connector passes a plan on without reading it, so B and D have to agree. Decision 3 below comes first.

**Worker uploads.** `workers.versions.create` takes `{ metadata, files?: [{ name, type, base64 }] }` and `workers.settings.edit`
takes `{ settings }`. Anything else is refused. The object is sent as one JSON part.

**Findings of session F** (comment on pull request 91), all four done: resources are found through an index, the upload format,
the reason `connector_busy` for a busy server, and the sample interval in Worker metrics.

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

## Second-stage transport audit

The [offline replay](../../architecture/transport-stage2.md) covers overlapping and incomplete pages,
deadlines, rate admission and persistent request accounting. The schema audit proceeds separately.
Live canary execution remains disabled.
