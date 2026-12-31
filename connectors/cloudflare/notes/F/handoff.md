# Session F handoff

Refs #12, #14, #16, #39, #42, #43, #45, #46, #52, #59, #79 to #83, #116, #129, #130, #131 (epics #54, #55, #56). `integration: mock` throughout.

| Read | For |
| --- | --- |
| [report.md](report.md) | Revisions, test matrix, skips, findings and the recommended order |
| [client-qualification.md](client-qualification.md) | Current MCP compatibility, cumulative review evidence, simulator coverage and recovery handoff |
| [issues.md](issues.md) | All 118 open issues: code, merge, criteria and what is missing |
| [walkthrough.md](walkthrough.md) | One question through all six sessions, and every way it is refused (#116) |
| [evidence/59.md](evidence/59.md) | For the reviewer of the tool contract |
| [pull-requests.md](pull-requests.md) | Where a reviewer begins in each open branch, and older ones as a record |
| [docs/STATUS.md](../../../../docs/STATUS.md) | The whole repository on one page |

## What is here

| Issue | Folder | Content |
| --- | --- | --- |
| #81 | `simulator/` | Operations with permissions, state, paging, faults, GraphQL, versions and rollouts. An unknown request is refused, and there is no way to the network |
| #79 | `mcp/` | MCP server over standard input and output. `compose.ts` joins the real handlers of A, C, D and E with B's policy; `evidence.ts` turns a scan into input for `cf_assess`; `offline.ts` starts the reading part |
| #80 | `clients/` | Python bridge, local model host, `local_agent.py` for whole tasks, controller bridge, recorded client runs |
| #82 | `evaluation/` | Scorecards for the core and the full connector, five gates, drift check, `integrate.py`, `python.sh` |
| #42 | `evaluation/scientific.py`, `evaluation/decisions.py` | S0 to S5 scoring, holdout custody, and five separate decisions |
| #43 | `evaluation/marketplace.py` | Which version of a specialist may be offered to a tenant for a purpose. The shelf is empty |
| #12, #45 | `src/gefi_model/controller`, `pilots/rehearsal.py` | Supervised drafts on a local forge, leases, recovery, three rehearsals (`gefi-model rehearse`) |
| #16 | `src/gefi_model/profiles/typescript` | Rules and change reader, with blind scores |
| #83 | `docs/reference/` | Handbook. `tools.md` is generated and every example is run |
| #85 | `docs/runbooks/` | Seven runbooks and a program that rehearses them |
| All | `tests/F/harness/stack.ts` | The full connector as one test object. `serve-stack.ts` offers it to Python |

## Wave 7

| Issue | What is new | Tests |
| --- | --- | --- |
| #12, #14, #39, #45 | `plugins/specialists.py` puts A's runtime behind the controller. `controller/consult.py` keeps each request in a journal before it is sent, so a stopped task goes on without asking twice | `tests/integration/test_consult.py` |
| #16, #45 | `controller/handoff.py`: task, evidence and scope of each handoff. Nobody approves their own work, and a review counts for one revision | `tests/integration/test_handoff.py`, `test_supervised.py` |
| #43, #129 | Listing, run and appeal documents, and a harness for a consumer | `marketplace_test.py`, `shelf_test.py` |
| #79, #80, #83 | HTTP for local tests only. [Why](../../docs/reference/http-transport.md) | `tests/F/http.test.ts`, `clients_test.py` |
| #82, #131 | `compare.py`, contradicting receipts, `like-github.sh` | `tests/F/evidence_test.py` |
| #46, #116 | One specialist from its question to its withdrawal | `tests/integration/test_platform_lifecycle.py`, `test_outcome_lineage.py` |

## Issues of wave 6

| Issue | Before | Now | Tests |
| --- | --- | --- | --- |
| #129 | `test_a_withdrawn_source_takes_the_offer_away` built a new market after the withdrawal, so it said nothing about a kept list | The marketplace asks the catalogue for its revision before each answer. The same receipt twice counts once | The same test now keeps the object. New: `test_a_right_that_ends_takes_a_warm_listing_away`, `test_a_change_during_the_answer_is_noticed`, `test_the_same_receipt_twice_changes_nothing_and_two_receipts_are_refused`, and four more |
| #130 | One gate was judged at a time, and types were trusted | `evaluation/phases.ts` reads documents strictly and decides the phases in order, from the whole history | `tests/F/phases.test.ts`, and a test in `decisions_test.py` that both languages use the same names |
| #131 | A green run could hide an empty suite or a skip. A composite could pass for the state of `main` | `evidence.py` in both CI jobs, `expected.json`, and `integrate.py` for one commit or for a composite that says so | `tests/F/evidence_test.py` |
| #79, #119 | F had its own converter | Session B's, with one stricter rule of the host | `tests/F/integration/evidence.test.ts` |
| #116 | Each session tested its part | `controller/trace.py`, `controller/peers.py` | `tests/integration/test_platform_trace.py`, `test_peers.py`, `tests/F/integration/walkthrough.test.ts` |

## Commands

In `connectors/cloudflare`:

```bash
npm run check
```

From the root, for the connector's Python files:

```bash
./connectors/cloudflare/evaluation/python.sh
```

From the root, the Python suites with the limits of GitHub's runners. Run nothing beside it:

```bash
PYTHON=.venv/bin/python ./connectors/cloudflare/evaluation/like-github.sh
```

The whole matrix is in [report.md](report.md#test-matrix).

## When a session pushes

1. Read the difference to the old pin. Search it for input, output, processes and network.
2. Set `sha`, `reviewed_sha` and `review` in `evaluation/pins.json`. `foreign` names older commits of Session F that a branch carries.
3. Run `integrate.py` with `--own` and your commit, fix only files of Session F, and report the rest to its owner.
   A run that is stopped midway leaves control groups named `gefi-run-*` and a mounted folder behind. B's tests of clean ends then
   fail in every later run on that computer, until you remove them.
4. Run `node docs/reference/generate.ts` if the contract, register or a handler changed.

## Next

The [report](report.md#next-engineering-work) lists the work by priority. For Session F first:

1. When a branch is merged: read what changed since its pin, raise its number in `expected.json` or list its new suite, and
   run `integrate.py --revision` on the new `main`.
2. When A's branch is merged: `plugins/specialists.py` calls `runtime.verify` for each answer and gives the limits of the task as `within`.
3. Independent review, first of `mcp/compose.ts` (can a tool appear that policy does not admit?), `evaluation/decisions.py` (can a mock
   pass?), `controller/peers.py` and `adapters/github/forge.py` (can it write outside the granted repository?),
   and `controller/consult.py` (can a stopped task ask twice?).

## Rollback

Close the pull request and delete the branch. No resource was created. After a merge, revert it. A controller journal that
the new version opened has more tables; the old version does not know them, so keep a copy of the file before the upgrade.

## Installed client rehearsal

[Installed connector readiness](installed-readiness.md) covers the packed stdio entry, a clean Python wheel consumer, exact-revision offline phase reporting and recovery. It also lists the live and independent evidence still required.
