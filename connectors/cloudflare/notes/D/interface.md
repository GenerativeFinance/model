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
| 4. Run | `runJob(plan, approvals, ports)` | A chain of receipts and a report |
| 5. Get back | `proposeRecovery(plan, report, inventory)` | A request for a new plan, which needs its own approvals |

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

### Approvals

- Every change needs its own approval, also in a rollback. It is bound to the target, the operation, the digests of the
  present and the wanted state, the environment, the plan, a cost limit, an expiry and a nonce.
- Approvals may arrive one by one. `Report.missing` names the resources that still need one.
- Nothing is claimed or sent until all of them are valid at the same moment. So their lifetimes have to overlap.
- Withdrawing any of them stops the job. One that only expires matters until its own change is finished.

## Through the connector

`ReleaseBook` in `release/connector.ts` offers Session A's `PlanPort` and a handler for `cf_deploy`.

| Step | Who | What |
|---|---|---|
| `publish(plan, validation, inventory, built, identity, site)` | Host | One plan in Session B's format for each Worker. Each commits to the whole release |
| `document(planDigest)` | Host | What the reviewer reads and signs |
| `cf_deploy` | Agent | One call for each Worker, with that Worker's approval |
| `confirm(planDigest, healthAnswer)` | Host | Opens the way for the next Worker |

- The lookup refuses with `approval_required` until every Worker has an approval, and with `in_progress` until the
  Workers ahead are healthy. Session A asks it before the policy, so a call that comes too early spends no approval.
- The handler uploads, sends all traffic to the new version and reads back. It answers `partial` with the gap
  `health_not_checked`, because an active version is not yet a healthy one.
- Bindings and secrets are taken over from the newest upload, and only while that is also the version in use.

Limits of this path:

- It refuses a gradual rollout, a change of bindings, a first deployment, and `placement`, `limits` or `assets`.
- After an upload whose deployment did not follow, the newest upload is not the version in use. The next release of that
  Worker is refused until a person has cleared this up.
- It does not go through `runJob`. The receipts, the environment lock and the recovery proposals of the engine do not
  apply. Session B's ledger and journal do.
- Progress is in the `Store`. The published plans are in memory, and a host that restarts has to publish them again from
  the saved plan and validation.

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

1. **Gradual rollout.** Session B's policy compares every request of a call with the one state in the plan. The second
   traffic step of a rollout always meets another state, so it would be refused. Production needs a gradual rollout.
   Until B's plan can hold one state for each step, the connector path covers one-step releases only.
2. **State digests.** This part has two: `stateDigest` for the engine and `servingDigest` for `cf_deploy`, because the
   handler sees only what the deployment list returns. B, C and D should agree on one rule.
3. **Names.** B says `d1`, `r2` and `kv`. This part says `d1_database`, `r2_bucket` and `kv_namespace`.
4. **Handlers that are missing.** B's policy lets only `cf_apply` and `cf_deploy` through. `cf_plan`, `cf_validate`,
   `cf_rollback` and `cf_job` are refused there as `operation_unregistered`, so writing them now would prove nothing.
   `cf_apply` is allowed but not written.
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

A one-step release of two Workers. The approval for `ref-b` arrives later than the one for `ref-a`, and nothing is sent
until both count. Taken from a simulated run:

```text
 1 planned                   received
 2 validated                 no_blockers
 3 awaiting_approval         needs_D
 4 awaiting_approval  ref-a  approval_held
 5 awaiting_approval  ref-b  approval_held
 6 authorized                approved
 7 dispatched         ref-a  upload
 8 verifying          ref-a  answered
 9 dispatched         ref-a  traffic_100
10 verifying          ref-a  answered
11 dispatched         ref-b  upload
12 verifying          ref-b  answered
13 dispatched         ref-b  traffic_100
14 verifying          ref-b  answered
15 verified           ref-b  read_back
```

## Limits

- The simulated provider follows the public documentation. It is not Cloudflare, and nobody compared the two.
- For most settings the simulated provider and the engine use the same function to work out the new state. The rehearsals
  therefore show that differences are found, not that Cloudflare would produce that state.
- The rehearsal of a migration uses SQLite in memory. D1 has its own limits and can behave differently.
- The rule check finds only plain expressions that block every request. A person still reads each firewall rule.
- Costs are the estimates in the plan. They are set aside and never measured.
- `FileStore` needs a local file system with hard links and one host.
