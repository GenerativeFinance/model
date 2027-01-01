# Session B handoff

Security boundary for model#62, #63, #64 and #70, and the isolation work for #5, #13, #19 and #44 (Session 4). How the
connector part works: [security.md](security.md). For a reviewer: evidence for [#59](evidence/59.md), [#63](evidence/63.md)
and [#64](evidence/64.md). Everything ran against synthetic data and mocks (`integration: mock`). No real account, token,
vault, machine, institution, network or paid call.

## Security reaudit

See the [authorization and audit review packet](security-reaudit.md) for the merged posture boundary, the restartable
one-revision regression commands, synthetic performance measurements and requirements for independent review and a real vault.


## Revisions

| What | Revision |
|---|---|
| Base of wave 7, `main` with PR 128 | `4c9f476c974109ff6f2253f5543d0bc2fff55165` |
| Branch | `claude/dreamy-turing-y2ohjj` |
| Code that was tested | `a22b7063a4c44be8c6cc035a173340be210c41bb` |

Waves 2 to 6 are in `main` (PR 138 and 139). Their results are in the history of this file. Other sessions' files were not changed.

## What is new in wave 7

| Part | What | Issue |
|---|---|---|
| Authority ledger (`policy/ledger.py`) | A halt, a revocation and a block work while the clock is behind, and a running guest stops. Rows name the digest of each approval and ticket and the bytes used, so edited ones are found. | #5 #63 |
| Grants (`policy/common.py`) | A grant for a folder no longer reaches files that steer tests, such as lock files, test setups and mocks. It has to name them. | #5 |
| Connector ledger (`audit/review.ts`) | `Gate` and `ConnectorAuthority` compare tables and events when they start, and refuse a ledger that disagrees. Costs, claims and the content of releases are compared too. | #63 #64 |
| Event ledger (`ops/events.py`) | Finds an invented run, a changed task and a beginning that was cut off. Before, those passed `verify`. | #64 |
| Runner (`src/gefi_model/runner`) | One test cannot write the outcome of another. A new file cannot take the place of a protected test. An early cancel is kept, and a clock that is set back ends a run. A launcher's answer is measured and limited by the host. `python -m gefi_model.runner.readiness` says what a host lacks. | #13 #19 #20 #24 |
| Backup (`ops/publish.py`, `ops/readiness.py`) | A lock file gets its name after it is locked. Links are refused. `ops probe FOLDER` says what a disk can promise. | #132 #146 |
| Posture (`posture/rules.ts`) | A host behind Access that can be reached past the proxy, more record types that point nowhere, and domains of a public bucket that nobody listed. The new inventory fields of PR 160 are used when they are there: HSTS, preview URLs, bucket addresses, domains and CORS, hosts of WAF rules, targets of records. | #70 |
| One converter (`tests/B/parity`) | 52 accounts for two projects through every converter, before and after C and F change. | #119 |
| Catalogue (`tests/B/catalogue.test.ts`) | The 18 tools against the text of the issue, and 1,773 damaged requests. | #59 |
| Removed safeguards (`tests/B/safeguards.ts`) | One checked result for each removal, for one candidate. Mixed, damaged, conflicting or missing results are refused. | #120 |
| Federated studies (`src/gefi_model/profiles/protocols`) | Small groups that any combination of rounds shows. Refused rounds, withdrawals, purpose and spending are carried into later rounds. A list of what people must verify first. | #44 |
| [Where an audit anchor could live](security.md#where-an-anchor-could-live) | A comparison on paper. Nothing was set up. | #64 |

## How to repeat the checks

Node 22.24, in `connectors/cloudflare`:

```bash
npm ci --ignore-scripts
```

```bash
npm run check
```

```bash
node tests/B/safeguards.ts --jobs 4
```

```bash
node tests/B/safeguards.ts --report
```

At the root:

```bash
uv run pytest
```

Do not run `tests/isolation` in two folders at once. The runner's tests count every guest on the machine.

## Results

Linux x86-64, at the revision above, `integration: mock`.

| Check | Result |
|---|---|
| `npm run check` in the connector | 1,651 tests: 1,645 passed, 0 failed, 6 skipped. The build works. |
| pytest, all of it, with real guests | 4,052 passed, 0 failed, 180 skipped. They need PostgreSQL, a product clone or another platform. |
| ruff, mypy (464 files), `schema check`, `evaluation/python.sh` | clean |
| All 15 open pull requests of 2026-12-27 together with this branch: connector | 1,819 tests: 1,805 passed, 0 failed, 14 skipped |
| The same tree, pytest without `tests/isolation` | 3,265 passed, 243 skipped, **1 failed**. `test_peers.py` of F does not fit the new call of C in PR 160. Reported to F. Not caused by this branch. |

One test of Session A, `canary-faults.test.ts`, fails under heavy load, because its processes are killed before they start. Reported.

## Removed safeguards

`tests/B/safeguards.ts` freezes a sorted manifest and keeps one checked result for each removal. A timeout, a dead process, a
failed test and an unnoticed removal are different outcomes, and each run needs a baseline that passes. How to run, read and
repeat it: [safeguards.md](safeguards.md). One complete run at one state of the source, which
[tests/B/safeguards.results.json](../../tests/B/safeguards.results.json) records:

| | Number |
|---|---|
| Removals and pairs tried | 735 of 735 |
| Noticed by a test | 676 |
| Not noticed and explained: equivalent, or another check stands behind it | 58 (5 and 53) |
| Not noticed and unproven | 1: the comparison after a migration in `audit/migrate.ts`. No input is known that makes it fail. |
| Open, hung, crashed, not run | 0 |

It took 33 minutes with 4 jobs and at most 3.2 GiB. 24 of the explanations are only words, and the report lists them for a reviewer. For
part of the time other tests ran on the same machine. A failed test counts at once, so one that fails only under load could have
passed for a detection. A run before this one, on a nearly equal state, gave the same picture with one open case, a check without effect that is now gone.

The Python part has no such harness. The wave's new guards were removed one at a time by hand: 31 in the runner, and those in the
ledgers. Each is noticed now.

**What this does not show.** The program only takes out conditions that refuse something, and moves limits by one step.
It says nothing about a safeguard that was never written, and it is not the independent acceptance of #63 or #64.

## Reviews of other sessions

Read only. **None is an independent human acceptance.** Every point went to its session with a reproduction.

| Work | Points | State |
|---|---|---|
| Session F, PR 137: forge, MCP policy filter, specialist admission, approval binding | 16 | Repaired, and the probes hold at `38f79ca9` (`claude/sweet-ride-oaxj3x`). **PR 137 alone still has five of them.** Session F knows which. |
| Session F, `mcp/evidence.ts` after its migration | 1 | Repaired at `9e7c495ee`. The parity check passes. |
| Session A, withdrawn evaluations | 1 | Repaired at `0d53996b` (PR 159). The check after the answer was only read. |
| Session D, `release/engine.ts` | 1 | A person's stop during the last reading came too late. Repaired at `ed1475b2b` (PR 149). |
| Session D, release manifest | 1 | Repaired at `854f4a01` (PR 157). |
| Session E, PR 144, 147, 148: rights, route import, trials | 9 | Repaired at `27ab5816`, `dd29ea2f`, `daa4c498`. `CeilingApproval` was read, not attacked again. |
| Session C, `retrieval/context.py` | 1 question | Asked in #65. Not reproduced. |

PR 145 was read and not probed. PR 141 to 143 were only skimmed. `release/restore.ts`, real GitHub behaviour and races between
two hosts were not reviewed.

## Not run

| Check | State |
|---|---|
| Independent review of this branch | `not_run`. Its author may not accept it. |
| Independent labels for the posture fixture | `not_run`. |
| Backup and restore on macOS, on a network file system, after a real power cut | `unavailable`. |
| A real virtual machine, Apple Silicon host or launcher | `unavailable`. 12 of the 16 steps in the checklist have no launcher yet. |
| A crash of a guest on a host with a core dump program | `not_run`. The limit is taken from the manual page. |
| GeFi's own Rust and pytest suites in the runner | `not_run`. |
| Live Cloudflare, canary, real token permissions, real vault, an anchor outside the host | `unavailable`. No credentials, and not authorized. |
| Real institutions, consents or secure aggregation | `unavailable`. A simulation shows no privacy and no cryptography. |

## Unresolved risks

- Whoever holds the ledger, the checkpoint file and the noted head together can rewrite history unnoticed.
- Neither a grant nor an approval names a model here. F's controller does since `38f79ca9`. A host that runs another one behind the same principal is not noticed.
- A test can give itself any outcome, because it shares a process with the code under test. In Rust, build scripts and macros
  can forge every outcome. The receipt says `tests_reported_by: guest`.
- A shared kernel remains. The runner certifies no boundary. A launcher whose `start` hangs also hangs the supervisor.
- A clock that jumped far ahead and wrote an event keeps the operations ledger at `limits_expired`. It needs a restore.
- Events from before this wave name no approval, ticket or claim. Those rows are only counted.
- The search for small groups in federated rounds stops at a limit and then says so. It does not see other studies.
- An upload without an answer needs an operator. Plans of version 1 trust the handler's digest and work in dev only.
- A public bucket whose domain is in a zone that nobody granted gives `not_assessed`, although it is known to be public.
- The author wrote the rules, the attacks and the labels.

## Open requests

1. **Owner: approvals in dev.** Every change needs a person here. model#59 would let some changes in dev pass without one.
2. **Owner: an anchor for the audit.** Who notes the digest each day, and where.
3. **A reviewer who did not write this** has to accept or reject it. Begin with the three evidence pages.
4. **Session F:** runner settings from the base commit. No list of files that steer tests is complete.
5. **Session C:** the days left on a certificate and the method an Access policy requires are still not in the inventory.
6. **Session 6:** agree the limits for CPU, memory and disk of a machine.
7. **Trust register:** `cloudflare` is missing in its closed list of systems, so `audit/register.ts` keeps its own.

## Rollback

Revert the commits of this branch. Before that, three things to know. A connector or authority ledger that the new comparison
refuses would be accepted by older code, so look at it first. Approvals bound to a test command are void either way, because the
harness files have new digests. A run journal opened by this version has one more table, `cancelled_early`.

## Cloudflare defensive follow-up

Refs #62, #63, #64, #70, #119 and #120. The [operator and regression guide](defensive-assessment.md) describes the
credential deadline checks, provider observation boundary, scoped posture comparison and commit-bound offline matrix.

The [posture evidence and independent-review checklist](posture-evidence.md) records the current
unknown-state regressions, exact-resource advisory handoff and 180-case offline evaluation for #70 and #119.

The [security regression review packet](independent-security-review.md) records new WAF and Access unknown-state
regressions, the authority-bound review document and the #63 and #64 replay checklist.
