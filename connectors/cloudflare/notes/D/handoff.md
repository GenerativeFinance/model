# Session D handoff

Refs #71, #72, #73, #74 (parents #51, #57). Read [interface.md](interface.md) first.

**Everything here is simulated. No Cloudflare request, Wrangler, Terraform or Pulumi run, remote migration, deployment or
credential was used. Nothing is qualified.**

## Revisions

| What | Commit |
|---|---|
| Base | `main` at `3ce8c2fbb427fb8c7553d3a1e47f3f77c5229e89` |
| Branch | `cf/d-operations`. It did not exist when this session started, so there was no earlier work to resume |
| GeFi, read only | `a81d26931d59006789e1157a0260df00c39da205` |
| Session A, merged locally | `a1c4a90aedb55a2fab70b28c0ff945f67ea37c89` (model PR 91) |
| Session B, merged locally | `8d60734f81a4bb6c8f99f791a776da09023ee325` |
| Session C, merged locally | `acbfc206c627d40f97f58c411729cfb31968d1b7` |
| Session F, merged locally | `58d9ccd4e66720fab77876c4a193f7c0894b5c39` |
| Operations status and limits, read | `737f7b9a0aec62b037f36ce3d1aaa995c851d4c5` (model PR 90) |

This branch imports nothing from another branch.

## Done

| Issue | Folder | What |
|---|---|---|
| #71 | `plans/` | Closed catalogue, canonical plans, importers, validation with all blockers |
| #72 | `release/` | Manifest rules equal to GeFi's Python module, approval checks, receipts, engine, simulated provider, recovery proposals, halt and budget readers |
| #73 | `changes/state/` | Migration journal, statement effects, rehearsal, interrupted runs, checks for D1, R2, KV, Queues and removal |
| #74 | `changes/protected/` | Checks for routes, DNS, transport security, shared rulesets, Access and secrets |
| All | `release/certification/` | Rehearsals and their evidence |

## Commands and results

There is no package file on this branch, because Session A owns it. Node 22.18 or newer runs the files directly.

```bash
node --test 'connectors/cloudflare/tests/D/*.test.ts'
```

```bash
node connectors/cloudflare/release/certification/run.ts
```

| Check | Result |
|---|---|
| Tests, clean clone, Node 22.24 | 87 passed, 0 failed |
| Tests, merged with Sessions A, B, C and F, Node 24.24 | 87 passed, 0 failed |
| Type check with Session A's settings, merged tree | No error in this session's files. 1 error in Session B's tests and 3 in Session F's tests |
| Deployment rehearsals | 29 of 29 as expected, 20 required |
| Recovery rehearsals | 16 of 16 as expected, 10 required |
| Resource, migration and settings rehearsals | 18 of 18 as expected |
| Refused approvals | 138 of 138 as expected, 100 required. The same plan then works with a genuine approval |
| Same evidence on every run and on both Node versions | `f8dbd84a7f4c57e640f291a0bf41707791b9bdb381ba5695faa3bb73dade2e36` |
| Measured load of all 201 rehearsals | 341 commands, 3702 reads, 0 duplicate effects, about 1 second, 152277 bytes of evidence |
| Manifest rules | Same manifests, byte for byte, as the pinned Python module on synthetic input |
| Each condition switched off once | 565 variants, 527 noticed by a test. The other 38 are mostly type checks that a second check repeats |

A failed control, as an example: `rollback-schema-moved-on` ends as `failed:validation_failed` with the blocker
`schema_incompatible` and no command. A successful one: `roll-back-unhealthy-release` returns all traffic to the earlier
version, and the first job ends as `failed` with the reason `recovered`.

## Not run

| Check | Status | Needs |
|---|---|---|
| Deployment, readback and recovery in a real account | `not_run` | An approved isolated lab |
| Restore of a real D1 backup | `not_run` | The same lab |
| Offline build with the product's pinned Wrangler | `not_run` | Its command is `wrangler deploy --dry-run`, and this session may not run `wrangler deploy` |
| Comparison of the simulated provider with Cloudflare | `not_run` | The same lab |
| Real release from GeFi's configuration | `unavailable` | The pinned configurations still hold placeholders instead of database IDs |
| Joining with the policy gate, inventory and `invoke` | `unavailable` | Reviewed revisions of Sessions A, B and C, and the decisions in interface.md |
| Independent review | `not_run` | Somebody who did not write this |

## Review needed

An independent reviewer should look at these first, because a mistake there is the most expensive:

1. `release/engine.ts`: what happens between a receipt and its command, and when an environment is freed.
2. `release/approval.ts`: whether anything is missing from what an approval is bound to.
3. `changes/state/migrations.ts`: whether any statement gets too harmless an effect.
4. `release/simulated.ts`: whether the provider behaves here as the documentation says.

## Rollback

Close the pull request and delete the branch. Nothing imports this code and nothing was created outside the repository.
