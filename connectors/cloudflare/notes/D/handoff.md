# Session D release and recovery follow-up

Refs #71, #72, #73, #74 and #124. See the [development rehearsal](development-rehearsal.md) for the mock procedure,
evidence boundaries, compatibility and independent review. An opening now binds current inventory and approval evidence.
Worker release documents bind the exact source SHA and manifest, and recovery preserves the engine job and policy release
identities separately.

# Session D handoff

Refs #71, #72, #73, #74 (parents #51, #57). Read [interface.md](interface.md) first.

**Everything here is simulated. No Cloudflare request, Wrangler, Terraform or Pulumi run, remote migration, deployment or
credential was used. Nothing is qualified.**

## Revisions

| What | Commit |
|---|---|
| `main` in this branch | `862463b16c0d1efc61406a0e97e96f60c8fbd441`. It holds model PR 99 and PR 103, the first two parts of this work, and the work of the other sessions up to PR 114 |
| Wave 5, `cf/w5-d-release-and-quant` | model PR 109, merged on 27 December 2026 |
| Wave 6, `cf/w6-d-evaluation-and-release` | model PR 136, merged on 27 December 2026 |
| Wave 7 | Drafts from `main` at `4c9f476`. See the next section |
| Recovered evaluation branch `claude/relaxed-edison-4cvwfi` | `9859e47455bcc415bbc27652bba82b3a6db5c4a0`, its eleven commits cherry-picked with `-x` |
| GeFi, read only | `a81d26931d59006789e1157a0260df00c39da205` |

PR 109 also holds the evaluation work for #6, #17, #18, #40, #41 and #46. That part
is described in `eval/QUALIFICATION.md` and touches nothing in `connectors/`.

## Drafts of wave 7

All start from `main` at `4c9f476`, are drafts, and wait for an independent review. Nothing is merged, deployed or qualified.

| Pull request | Head | What | Issues |
|---|---|---|---|
| [143](https://github.com/GenerativeFinance/model/pull/143) | `27df1a5` | A forecast gain is harder to claim | #41, #134, #153 |
| [149](https://github.com/GenerativeFinance/model/pull/149) | this branch | Release reliability | #71 to #74, #124 |
| [155](https://github.com/GenerativeFinance/model/pull/155) | `a4365d6` | Second derivation of every calculation, four more models | #17, #18, #40 |
| [157](https://github.com/GenerativeFinance/model/pull/157) | `854f4a0` | Tools for blinded tasks, reconciliation, disabled dossier of GF-M38. Built on 155 | #6, #18, #42, #46, #123 |

What the merged work on three issues still lacks:

| Issue | Done and tested | Open |
|---|---|---|
| #123 | The five pairs once each, claims by protocol, disabled pack that replays, generations | Session C's snapshot digest. Decision about the pairs by the owner of the evidence |
| #124 | Record, comparison, epochs, matrix, checklist. The gaps found by the audit are fixed in 149 | Independent review. A real restore was not tried |
| #134 | Blocks inside runs, counts, refusals, compatibility mode. The last way around it is closed in 143 | Independent review of the statistics |

For Session F: the dossier of GF-M38 is in 157 under `eval/GF-M38-DOSSIER.md`. Six output fields that no document defines
are in [issue 158](https://github.com/GenerativeFinance/model/issues/158).

## New in wave 7, on `cf/w7-d-release-reliability`

An audit of the merged code, made by a separate agent with fault injection, found the points below. 28 of its 31 tests
failed on `main` at `4c9f476`. All of them are fixed, and the tests are in `tests/D/loss.test.ts` and
`tests/D/meaning.test.ts`. An audit by an agent is not the independent review that the issues ask for.

| Weight | What was wrong | Issue |
|---|---|---|
| High | A recovery that ended between taking the environment and writing its receipt gave the broken environment away | #71, #124 |
| High | A halt, a withdrawal or a restore during the last reading before a command did not stop the command | #71 |
| High | SQL that deletes rows could count as `additive`: through a trigger, a table named as a string, a renamed table, or a table called `trigger` | #73 |
| Medium | A restore did not compare the owner, and forgot an uncertain command that only the witness knew | #124 |
| Medium | A lost or changed owner line went unnoticed | #124 |
| Medium | Nested settings of a build vanished without a word | #72 |
| Medium | Outside the connector, a plan could list other bindings than the verified build | #72 |
| Medium | A Worker with Durable Objects could be removed without a tested copy of its data | #73, #74 |
| Low | A lost create counted as harmless when somebody else had taken the name | #71 |
| Low | A Terraform update that removes a field was not refused | #71 |
| Low | A drop was allowed while an unknown user of the database was listed | #73 |

The audit found nothing in: repeated effects at any point of failure, approvals with changed fields, wrong signers or a
used nonce, and the receipts.

**For Session F.** `releasePreflight` takes the built configurations now (`built`). It is optional, because
`tests/F/harness/stack.ts` does not pass it yet. Please pass `{ configs: world.built, target: null }`. After that the
field should become mandatory. A host that uses `ReleaseBook` has the comparison already.

## New in wave 5

**Three ways in which the merged code was too trusting, all fixed.** Each has a test that fails on the old code.

1. A rollback passed although the version in use was missing from the inventory.
2. A deploy took over bindings and secrets although the list of versions was empty.
3. A database whose migration history nobody had read counted as one without migrations.

Also new: the inventory of Session C is joined with our records of each upload (`release/evidence.ts`). A stored build can
be rehearsed offline (`release/certification/build.ts`). A release can name a build target for each component, which GeFi's
regional siblings need. Changes that destroy messages, break serving code, take a whole zone, or soften a firewall or an
Access policy are refused or shown as critical.

## New in wave 6, on `cf/w6-d-evaluation-and-release`

A separate draft pull request that builds on PR 109. None of this is covered by PR 109's CI, and PR 109's results do not
include it.

- **#124.** A release store that was put back from a backup stays closed until it fits the approvals, the inventory and
  the migrations. See [restore.md](restore.md). The engine also reads Session C's `resourceEvidence` now.
- **#123.** Each result of a study keeps its own question, and the disabled pack of GF-M38 exists. See
  `eval/QUALIFICATION.md`.
- **#134.** Forecast blocks no longer cross a missing quarter. See `cases/quant/FORECAST-SAMPLING.md`.
- **#46.** A release manifest of a specialist with ten prerequisites. Session F's S0 to S5 result is one of them.
  Session B's six points on it are fixed. Evidence now needs a list of accepted `signers`, a `verdict` in each decision,
  and a rehearsal of exactly this pack.

Checks of wave 6 with the review fixes of PR 109 merged, at `4911860` (only this file changed after it):

| Check | Result |
|---|---|
| All connector tests, Node 22 | 1525 passed, 0 failed, 4 skipped |
| Tests of this part, Node 22 and 24 | 179 passed, 0 failed |
| Rehearsals of the engine | 235 of 235, the same evidence digest as on PR 109 |
| Restore cases | 211 of 211: 25 accepted, 156 held, 30 denied. No effect twice |
| Format, lint, types, schema check, generated files, build | No error |
| Root Python tests | Passed, isolation and security in runs of their own (1230 passed, 5 skipped). Beside other suites, `tests/isolation` failed three times, with 2 to 11 failures |
| Evaluation tests with a clone of GeFi | 60 passed, 3 skipped because numpy is not installed |
| Other tests that need a clone, install of the wheel | `not_run` |

In these failures, a control group was still there after a cancelled run. Later tests expect a clean machine and fail until
that empty group is removed. It happens now and then when several suites share the machine.
The tests belong to another session and were not changed.

What other sessions need to know:

| Session | Point |
|---|---|
| A | A host that wants restores noticed passes `gate` to `ReleaseBook`. Without it nothing changes |
| B | The restore check reads the ledger's epoch and its revocations. After a restore the epoch has to move |
| C | `eval studies report` prints a digest of the register. The snapshot of #121 was not available, so its digest is not linked yet |
| E | A recommendation about a specialist ends with the evidence generation that it names (`studies.stands`) |
| F | The release decision stays yours. The manifest reads your result and never makes one |

## Changed after reviews of PR 109

Session B at `c0b887f` and session F at `20b3e44`:

- A migration that removes something is refused with `version_evidence_missing` when the serving version binds the database
  but its record names no position. Before, that counted as compatible.
- Removing, disabling or changing a rule that runs a managed ruleset (`execute`) is critical, and so is taking a group out
  of a deny policy.
- `dns_loop` ignores letter case and a dot at the end.
- When a running version answers as another release, its record stays but carries `contradicted: true`. A migration then
  treats its needs as unknown. A rollback may still lead past it, because that is the way out.

Earlier:

Session F had an agent read the diff at `a2cf6b6`, and Session B joined it with its own branch. Neither is an acceptance.

- A change that a rule refuses is now reported as `denied/policy_denied`. Before, the caller heard `stale/source_changed`
  and was sent to plan the same change again. `cf_validate` names the rule. Blockers that say the account moved on, such
  as `remote_changed` or `newest_upload_from_elsewhere`, still give `source_changed`.
- Moving an existing rule that skips checks to a place before a rule that blocks is now critical (`weakens_firewall`).
- Session B's `cf/w5-b-security-assurance` refuses a settings change that leaves out a nested setting that is
  set, and its ledger file has to be created again. That branch is in `main` now, and our tests pass with it.
- The findings about the evaluation are answered in `eval/QUALIFICATION.md`.

## Decision

On 2026-12-25 the owner chose one approval for each Worker, with the release waiting for all of them. The engine applies
it to every changed resource.

## Done

| Issue | Folder | What |
|---|---|---|
| #71 | `plans/` | Closed catalogue, canonical plans, importers, validation with all blockers |
| #72 | `release/` | Manifest rules equal to GeFi's Python module, approval checks, receipts, engine, simulated provider, recovery proposals, halt and budget readers |
| #72, #73, #74 | `release/connector.ts`, `release/live.ts` | All six change tools of the connector on that engine |
| #73 | `changes/state/` | Migration journal, statement effects, rehearsal, interrupted runs, checks for D1, R2, KV, Queues and removal |
| #74 | `changes/protected/` | Checks for routes, DNS, transport security, shared rulesets, Access and secrets |
| All | `release/certification/`, `tests/D/matrix.ts` | Rehearsals of the engine, and failures through the whole connector |

## Commands and results

Run in `connectors/cloudflare` after `npm ci`.

```bash
npx tsc -p tsconfig.json
```

```bash
node --test 'tests/D/*.test.ts'
```

```bash
node release/certification/run.ts
```

```bash
node tests/D/matrix.ts
```

Through the whole connector: Session A's `invoke`, Session B's policy and ledger, this engine and Session F's simulator,
all `integration: mock`. A command is a request that changes something. An effect is a change that the simulator made.

| Group | Required | Run, all as expected | Reads | Commands | Effects |
|---|---|---|---|---|---|
| Releases and settings | 50 | 57 | 1758 | 307 | 294 |
| Recovery | 30 | 54 | 1722 | 313 | 313 |
| Refused authority | 300 | 346 | 528 | 80 | 80 |
| Process ended in the middle of a call | 100 | 175 | 1674 | 250 | 250 |

- Refused authority: no attacked call sent a command. The commands in the table belong to steps that were allowed before
  the attack. The same seven calls work without an attack.
- Ended processes: one case for each write to the store and each side of each contact with the provider. No case sent a
  command twice, and none was called complete without being so. 45 cases stay open although the change is in effect,
  because the answer was lost. The environment stays closed there until an operator signs a resolution.
- `tests/D/evidence.test.ts` follows one release from the MCP requests to the last audit receipt and compares plan,
  target, body, artifact, observed state, version, readback and approval at every step.

| Check | Result |
|---|---|
| Tests of this part, Node 22 and 24 | 159 passed, 0 failed |
| All connector tests with `main` merged, Node 22 | 1505 passed, 0 failed, 4 skipped |
| Type check, generated files and types of the build | No error |
| Rehearsals of the engine | 235 of 235 as expected, 0 duplicate effects, evidence `dffc5c7e4001d1d40e679028fa0cc9e8540779cd368e84c1444920d4813d9770`. Only the count of reads (4,466, now 4,534) differs from the evidence before the review fixes |
| Stored synthetic build, manifest written by GeFi's own module | Released and taken back. 64 interruptions: 52 finish, 12 stop with a named step because nobody can know whether the command left. No effect twice |
| 169 refusals in `plans/`, `changes/`, `release/`, each removed once | 168 noticed by a test. The last one is equivalent, because a second check gives the same refusal. Counted at `b094b04` and not repeated for the review fixes |
| 34 safeguards of the connector path, each switched off once, in wave 4 | 29 noticed by a test. The other five are a second line: the engine asks twice, or Session B's ledger, its policy or the health question refuses the same case. Counted at `4652a93`, before the last merge with Session B, and not repeated |

CI on `c0b887f` failed four tests of Session F. Its demo change shortened the retention of a queue from four days to one,
which deletes messages, and this part refuses that without a plan for the data. Session F changed the demo in model PR 111.
The refusal is unchanged.

Root Python checks with `main` merged: formatting, lint, types and schema check pass. The tests pass without a clone of GeFi:
the isolation tests in a run of their own (1123), all others in a full run. In that full run, 13 isolation tests failed and 6 had errors,
because a second copy of them was stopped at the same time on this machine and left two empty control groups behind. With the clone, the
evaluation tests for product, kernels, venture and corporate finance pass too (38). The other tests that need a clone are `not_run` on this merge.

## Not run

| Check | Status | Needs |
|---|---|---|
| Deployment, readback and recovery in a real account | `not_run` | An approved isolated lab |
| Restore of a real host's release store | `not_run` | A host. The rehearsal copies and puts back a store in memory |
| Production rollout | `unavailable` | The lab first, then a separate decision and review. The rollout here is simulated |
| Restore of a real D1 backup | `not_run` | The same lab |
| Offline build with the product's pinned Wrangler | `not_run` | Its command is `wrangler deploy --dry-run`, and this session may not run `wrangler deploy` |
| Comparison of the simulated providers with Cloudflare | `not_run` | The same lab |
| Real release from GeFi's configuration | `unavailable` | The pinned configurations still hold placeholders instead of database IDs |
| Migrations, secrets, removals, creations and security rules through `cf_apply` | `unavailable` | Refused on purpose. Their checks are in `changes/` |
| Joining with a scan of a real account | `not_run` | The same lab. With Session C's synthetic account it is tested |
| Session A's third argument of `PlanPort.get` | `not_run` | Its pull request. This code does not need it |
| Independent review | `not_run` | Somebody who did not write this |

## Reviewed so far

Session B read `release/connector.ts`, `live.ts`, `families.ts` and `approval.ts` at `498b273` and called it a review, not
an acceptance. It found no way to send a request that its policy did not grant. Its two points are fixed: a stored plan is
now checked in every field against its document, and the receipts name the approval that the call used. Anybody who can
write to the store could still add versions to `good/` and `origins/`, so the store has to belong to the host alone.

## Review needed

An independent reviewer should look at these first, because a mistake there is the most expensive:

1. `release/evidence.ts`: can a version that nobody can account for still pass as known?
2. `release/engine.ts`: what happens between a receipt and its command, and when an environment is freed.
3. `release/connector.ts`: `#ready`, `#run` and `#refuse`. When does a call send, and what does the caller hear?
4. `release/live.ts`: what counts as refused, and what as unknown.
5. `release/approval.ts`: whether anything is missing from what an approval is bound to.
6. `changes/state/migrations.ts`: whether any statement gets too harmless an effect.
7. `release/restore.ts` (wave 6): can an environment open while something is unexplained?
8. `release/simulated.ts` and Session F's simulator: whether they behave as Cloudflare's documentation says.

## Rollback

Revert model PR 109. Without it the three faults above are back, so do not use the older code for a rollback. No other
session imports the new files and nothing was created outside the
repository. Stored plans and receipts of this part exist only in rehearsals.

## Dependency and rollback follow-up

Refs #71, #72, #73, #74 and #124. The [dependency rehearsal](dependency-rehearsals.md) records canonical ordering,
exact precondition checks, reverse rollback order, the offline interruption matrix and unresolved production gates.

The [disaster recovery rehearsal](disaster-recovery.md) adds provisioning cuts to dependency-ordered releases and
documents durable restart checkpoints, delayed health confirmation and the operator recovery checklist.
