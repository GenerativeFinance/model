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
| Session A, checked against | `70d6026ca243267e55de18c297e485bb2ec92c11` (model PR 91) |
| Session B, read | `19b213cca15f8890359f9d86af18a615c1fd1ab1` |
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

RESULTS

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
