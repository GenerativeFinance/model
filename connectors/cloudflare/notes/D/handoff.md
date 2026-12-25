# Session D handoff

Refs #71, #72, #73, #74 (parents #51, #57). Read [interface.md](interface.md) first.

**Everything here is simulated. No Cloudflare request, Wrangler, Terraform or Pulumi run, remote migration, deployment or
credential was used. Nothing is qualified.**

## Revisions

| What | Commit |
|---|---|
| Base | `main` at `9a937815e8ccd82fa853967f9a206f446120b2f3`, which holds the merged work of Sessions A to F and model PR 94 |
| Branch | `cf/d-operations` |
| GeFi, read only | `a81d26931d59006789e1157a0260df00c39da205` |

`release/connector.ts` imports Session A's contracts. Its test also imports the code of Sessions B and F. Nothing else in
this part imports another session's package.

## Decision

On 2026-12-25 the owner chose one approval for each Worker, with the release waiting for all of them. The engine applies
it to every changed resource. Until then, one approval covered a whole release.

## Done

| Issue | Folder | What |
|---|---|---|
| #71 | `plans/` | Closed catalogue, canonical plans, importers, validation with all blockers |
| #72 | `release/` | Manifest rules equal to GeFi's Python module, approval checks, receipts, engine, simulated provider, recovery proposals, halt and budget readers |
| #73 | `changes/state/` | Migration journal, statement effects, rehearsal, interrupted runs, checks for D1, R2, KV, Queues and removal |
| #74 | `changes/protected/` | Checks for routes, DNS, transport security, shared rulesets, Access and secrets |
| All | `release/certification/` | Rehearsals and their evidence |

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

| Check | Result |
|---|---|
| Tests of this part, Node 22.24 and 24 | 102 passed, 0 failed |
| Tests of Sessions A, B, C, E and F on this branch, Node 22.24 | 294, 68, 147, 117 and 188 passed, 0 failed |
| Type check, generated schemas and build of the whole package | No error |
| Deployment rehearsals | 34 of 34 as expected, 20 required |
| Recovery rehearsals | 16 of 16 as expected, 10 required |
| Resource, migration and settings rehearsals | 18 of 18 as expected |
| Refused approvals | 162 of 162 as expected, 100 required. The same plan then works with genuine approvals |
| Same evidence on both Node versions | `5bcf9cc099f2c2e25ed8327039f2560b55efbbc317f271805a9f483b7d19a9ec` |
| Load of all 230 rehearsals | 383 commands, 4135 reads, 0 duplicate effects, about 1 second |
| Release of two Workers through `invoke`, the policy, the ledger and the simulator | Passed, `integration: mock` |
| Manifest rules | Same manifests, byte for byte, as the pinned Python module on synthetic input. Not repeated here |
| Each condition switched off once, in approval, engine, journal and connector | 177 variants. 13 are not noticed, mostly because another check gives the same result |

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
| Gradual rollout, rollback, planning and job status through the connector | `unavailable` | Changes in Session B's policy, see interface.md |
| Joining with Session C's inventory | `not_run` | An adapter from its snapshots to `Inventory` |
| `bindings_inherit=strict` against a provider | `not_run` | Session F's simulator refuses this documented parameter. The test takes it out of the request after checking it |
| Independent review | `not_run` | Somebody who did not write this |

## Review needed

An independent reviewer should look at these first, because a mistake there is the most expensive:

1. `release/engine.ts`: what happens between a receipt and its command, and when an environment is freed.
2. `release/approval.ts`: whether anything is missing from what an approval is bound to.
3. `changes/state/migrations.ts`: whether any statement gets too harmless an effect.
4. `release/connector.ts`: whether taking bindings and secrets over from the newest upload is right in every case.
5. `release/simulated.ts`: whether the provider behaves here as the documentation says.

## Rollback

Revert the pull request. No other session imports this code and nothing was created outside the repository. Approvals in
the format `d1` are no longer read, but none exist outside the rehearsals.
