# Session D handoff

Refs #71, #72, #73, #74 (parents #51, #57). Read [interface.md](interface.md) first.

**Everything here is simulated. No Cloudflare request, Wrangler, Terraform or Pulumi run, remote migration, deployment or
credential was used. Nothing is qualified.**

## Revisions

| What | Commit |
|---|---|
| `main` in this branch | `e1d5568`. It holds model PR 99 and PR 103, the first two parts of this work |
| Wave 5, `cf/w5-d-release-and-quant` | model PR 109, a draft |
| Recovered evaluation branch `claude/relaxed-edison-4cvwfi` | `9859e47455bcc415bbc27652bba82b3a6db5c4a0`, its eleven commits cherry-picked with `-x` |
| GeFi, read only | `a81d26931d59006789e1157a0260df00c39da205` |

PR 109 needs no other open pull request. It also holds the evaluation work for #6, #17, #18, #40, #41 and #46. That part
is described in `eval/QUALIFICATION.md` and touches nothing in `connectors/`.

## New in wave 5

**Three ways in which the merged code was too trusting, all fixed.** Each has a test that fails on the old code.

1. A rollback passed although the version in use was missing from the inventory.
2. A deploy took over bindings and secrets although the list of versions was empty.
3. A database whose migration history nobody had read counted as one without migrations.

Also new: the inventory of Session C is joined with our records of each upload (`release/evidence.ts`). A stored build can
be rehearsed offline (`release/certification/build.ts`). A release can name a build target for each component, which GeFi's
regional siblings need. Changes that destroy messages, break serving code, take a whole zone, or soften a firewall or an
Access policy are refused or shown as critical.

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
| Process ended in the middle of a call | 100 | 174 | 1648 | 247 | 247 |

- Refused authority: no attacked call sent a command. The commands in the table belong to steps that were allowed before
  the attack. The same seven calls work without an attack.
- Ended processes: one case for each write to the store and each side of each contact with the provider. No case sent a
  command twice, and none was called complete without being so. 45 cases stay open although the change is in effect,
  because the answer was lost. The environment stays closed there until an operator signs a resolution.
- `tests/D/evidence.test.ts` follows one release from the MCP requests to the last audit receipt and compares plan,
  target, body, artifact, observed state, version, readback and approval at every step.

| Check | Result |
|---|---|
| Tests of this part, Node 22 and 24 | 135 passed, 0 failed |
| Tests of Sessions A, B, C, E and F on this branch, Node 22 and 24 | 870 passed, 2 failed, 2 skipped. The base branch without this work fails the same two: `b-policy.test.ts` ("every reason has a public code") and `full-stack.test.ts` ("Session B refuses them until its port knows them") in `tests/F/integration` still describe Session B before its newest commit |
| Together with Sessions A `3699a25`, B `1c46406` and F `738273b` | All 134 pass. Eight of F's integration tests fail, because its test host is still written for an older version of this code |
| Type check, generated schemas and build of the whole package | No error |
| Rehearsals of the engine | 230 of 230 as expected, 0 duplicate effects, evidence `5bcf9cc099f2c2e25ed8327039f2560b55efbbc317f271805a9f483b7d19a9ec` on both Node versions |
| 34 safeguards of the connector path, each switched off once | 29 noticed by a test. The other five are a second line: the engine asks twice, or Session B's ledger, its policy or the health question refuses the same case. Counted at `4652a93`, before the last merge with Session B, and not repeated |

The root Python checks pass here, except nine cases in `tests/isolation/test_containment.py`. They fail in this container
without this work as well, and this work changes nothing outside `connectors/`. CI has the last word.

## Not run

| Check | Status | Needs |
|---|---|---|
| Deployment, readback and recovery in a real account | `not_run` | An approved isolated lab |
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
7. `release/simulated.ts` and Session F's simulator: whether they behave as Cloudflare's documentation says.

## Rollback

Revert model PR 109. Without it the three faults above are back, so do not use the older code for a rollback. No other
session imports the new files and nothing was created outside the
repository. Stored plans and receipts of this part exist only in rehearsals.
