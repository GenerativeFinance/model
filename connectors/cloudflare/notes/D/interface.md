# Change plans, releases and recovery

This is Session D's part of the Cloudflare connector. It plans a change, checks it, carries it out against a simulated
provider and shows how to get back. It cannot reach Cloudflare. The engine refuses any provider that does not say it is
simulated.

## How a change runs

| Step | Code | What comes out |
|---|---|---|
| 1. Describe | `plans/imports.ts`, `release/compose.ts` | Typed changes from a Terraform plan, a Pulumi preview or a verified offline Wrangler build |
| 2. Compile | `compilePlan(request, inventory)` | A `ChangePlan` whose digest covers every field |
| 3. Check | `validatePlan(plan, inventory, policy, now, preflights)` | Every blocker by code. Nothing is written |
| 4. Run | `runJob(plan, approval, ports)` | A chain of receipts and a report |
| 5. Get back | `proposeRecovery(plan, report, inventory)` | A request for a new plan, which needs its own approval |

`runJob` can be called again at any time, also in a new process. It continues from the receipts.

### States

```text
planned -> validated -> awaiting_approval -> authorized -> dispatched -> verifying -> verified
                                                              |  ^          |
                                                              v  +----------+  next step of the same plan
                                                       unknown_effect -> verifying (found by reading) or failed

most states -> failed | halted -> recovering -> failed (reason `recovered` or `recovery_failed`)
```

A job that was recovered stays `failed`, as in GeFi's release module. `TRANSITIONS` in `release/journal.ts` is the full table.

### Rules that hold everywhere

- The receipt for a command is on disk before the command is sent. A command is never sent twice.
- Before every command the engine asks again: halt, expiry, revocation, policy epoch, environment owner, present state.
- A lost answer is settled by reading. If nothing is visible, the job fails, stays listed as unresolved and keeps the
  environment, because the command may still arrive.
- One job owns an environment. Only an approval that names this job in `recovers` can hand the environment over.
- A new resource is never deleted automatically. The recovery proposal lists it under `leftInPlace`.
- Returning to an earlier Worker version is no evidence about data. Every report says `dataRestored: false`.

## Ports

| Port | Owner | Here |
|---|---|---|
| `Inventory` | Session C | What exists now, by reference |
| `Provider` | Sessions A and F | `release/simulated.ts` |
| `Authority` | Session B | Signature, revocation, epoch and halt. The rehearsals use fixed public test keys |
| `Budget` | model PR 90 | `DailyBudget` in `release/ops.ts` reads its limits |
| Halt | model PR 90 | `readOpsStatus` reads the output of `gefi-model ops status`. Anything stale or unclear counts as halted |
| `Store` | host | `FileStore` and `MemoryStore` |

### Differences from the other sessions that need a decision

1. **Approval.** Session B's plan document names one resource. A release plan here covers several under one approval, so
   that nobody can approve half a release. Session A's contract binds an approval to the plan digest and allows both, but
   `cf_deploy` names a single `bundleDigest`. Either B accepts a plan with several resources, or a release is split.
2. **State digests.** A plan names the digest from `stateDigest`. B and C must use the same fields: identity, manager,
   project, environment, region and state.
3. **Names.** B says `d1`, `r2` and `kv`. This part says `d1_database`, `r2_bucket` and `kv_namespace`.
4. **Handlers.** Session A expects a `PlanPort` and `ToolHandlers` for `cf_plan`, `cf_validate`, `cf_apply`, `cf_deploy`,
   `cf_rollback` and `cf_job`. They are not written. They need the contracts of model PR 91, which still change, and a
   decision on point 1. Each change will have to pass the `stateDigest` that was just read as `observedDigest`.
5. **Missing rows in the register of issue 60.** There is no row for a first Worker deployment, for a deployment with a
   Durable Object lifecycle change, or for changing or removing a queue consumer or a custom domain. These are refused.

## Refusals that a caller will meet

| Code | Meaning | What to do |
|---|---|---|
| `stale_base`, `remote_changed` | Somebody changed the resource | Read again and make a new plan |
| `release_in_progress` | Another job owns the environment | Finish that job, or recover it |
| `effect_not_observed` | The answer was lost and nothing is visible | A person looks at the provider before anything else |
| `effect_not_visible` | A secret may or may not have been rotated | Rotate again with a new vault version |
| `migration_partial` | Some migration files were applied | Decide between a new plan for the rest and the tested restore |
| `restore_not_tested` | No tested restore of this exact state | Test one first, also in development |
| `schema_incompatible` | The old code does not fit the present schema | Correct forward |
| `lifecycle_incompatible`, `lifecycle_deploy_not_registered` | A Durable Object lifecycle change is in the way | Correct forward. There is no force flag |
| `secret_changed_since` | A secret changed after the wanted version | Correct forward. There is no force flag |
| `binding_placeholder` | The configuration still has a placeholder instead of an ID | Fill it in the product repository |
| `journal_damaged` | A receipt is not what was written | Stop. Keep the files for investigation |

Escalate to a person whenever a report has entries under `unresolved`. Do not rerun with a new plan to find out.

## Sample

A release where a model tries to approve, a person approves, the new version is unhealthy at 10 percent, and a second
approved plan goes back. Taken from a simulated run:

```text
release                                              return
 1 planned            received                       1 planned            received
 2 validated          no_blockers                    2 validated          no_blockers
 3 awaiting_approval  needs_D                        3 awaiting_approval  needs_H
 4 awaiting_approval  approval_refused_approver_not_human
 5 authorized         approved                       4 authorized         approved
 6 dispatched  ref-a  upload                         5 dispatched  ref-a  rollback
 7 verifying   ref-a  answered                       6 verifying   ref-a  answered
 8 dispatched  ref-a  traffic_10                     7 verified    ref-a  read_back
 9 verifying   ref-a  answered
10 failed      ref-a  readback_not_ok
11 recovering         recovery_approved
12 failed             recovered
```

## Limits

- The simulated provider follows the public documentation. It is not Cloudflare, and nobody compared the two.
- For most settings the simulated provider and the engine use the same function to work out the new state. The rehearsals
  therefore show that differences are found, not that Cloudflare would produce that state.
- The rehearsal of a migration uses SQLite in memory. D1 has its own limits and can behave differently.
- The rule check finds only plain expressions that block every request. A person still reads each firewall rule.
- Costs are the estimates in the plan. They are set aside and never measured.
- `FileStore` needs a local file system with hard links and one host.
