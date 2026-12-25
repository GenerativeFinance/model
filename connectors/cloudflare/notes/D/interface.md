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

`ReleaseBook` in `release/connector.ts` offers Session A's `PlanPort` and the handlers `cf_plan`, `cf_validate`,
`cf_apply`, `cf_deploy`, `cf_rollback` and `cf_job`. The three that change something run the same engine as `runJob`. So
the receipts, the environment lock, the lease, the readback and the recovery of the engine apply to every call.

| Step | Who | What |
|---|---|---|
| `draft(request)` | Host | The wanted changes, as input for `cf_plan` |
| `cf_plan`, `cf_validate` | Agent | One plan for each resource, in Session B's format `gefi.cloudflare.plan.v2`, and every blocker. Nothing is sent |
| `document(planDigest)` | Host | What the reviewer reads and signs |
| `reserveRelease` of Session B | Host | Takes the environment for a release of several resources, after a look at each |
| `cf_apply`, `cf_deploy`, `cf_rollback` | Agent | One resource for each call, and at most one traffic step |
| `confirm(planDigest, healthAnswer)` | Host | Answers the health question of a Worker. Only then does the next traffic step go out |
| `settle(planDigest)` | Host | Finishes a change that takes time to spread, such as DNS, from a new snapshot. It sends nothing |
| `stop(planDigest)` | Person at the host | Stops a release, also before it began. An agent stops a running one with `cf_job` |
| `evidence(planDigest)` | Host | Plan, artifact, approval, observed state, body, version and readback of each step, in one file with a digest |

What the host has to supply is the interface `Host`. `ended` tells it that a release is over before its last step, so that
it ends the release in Session B's ledger too.

What a caller sees:

- `partial` with the gap `health_awaited`: the step is in effect, and its health is not known yet.
- `unknown_effect`: something may have changed. Reading settles it later. Nobody else gets the environment until then.
- Most refusals of the ledger, such as a reservation that is missing or an environment in use, arrive as `denied/policy_denied`.
- An idempotency key is used up by a refused call as well. The next attempt needs a new one.

Limits of this path:

- It refuses a change of bindings, a first deployment, `placement`, `limits` and `assets`. Migrations, secrets, removals,
  creations and security rules each have their own refusal in `cf_apply`. They keep the checks in `changes/`.
- An upload takes bindings and secrets over from the newest upload. The connector notes for each of its uploads where they
  came from. If the newest upload and the version in use have one origin, for instance after a rollback, the next release
  goes on. If somebody else uploaded in between, or the answer to an upload was lost, `cf_validate` reports
  `newest_upload_from_elsewhere` and `cf_deploy` refuses until a person has cleared this up.
- When the answer to a changed setting is lost, both the engine and Session B's ledger settle it by reading in the same
  call. When the process ends before that, or an upload loses its answer, an operator has to sign a resolution.
- An agent can ask `cf_job` only about a release that Session B's ledger knows, so from its reservation on.
- The covered fields of each kind in `release/families.ts` and in `SETTINGS` of `policy/state.ts` have to be the same.
- Approvals for a release have to last until its last step, soaks included.
- The gradual rollout is simulated. No production rollout is supported.

## Ports

| Port | Owner | Here |
|---|---|---|
| `Inventory` | Session C | What exists now, by reference |
| `Provider` | Sessions A and F | `release/simulated.ts` |
| `Authority` | Session B | Signature, revocation, epoch and halt. The rehearsals use fixed public test keys |
| `Budget` | model PR 90 | `DailyBudget` in `release/ops.ts` reads its limits |
| Halt | model PR 90 | `readOpsStatus` reads the output of `gefi-model ops status`. Anything stale or unclear counts as halted |
| `Store` | host | `FileStore` and `MemoryStore` |

### Differences from the other sessions

1. **Names.** B says `d1`, `r2` and `kv`. This part says `d1_database`, `r2_bucket` and `kv_namespace`. The connector translates.
2. **Missing rows in the register of issue 60.** There is no row for a first Worker deployment, for a deployment with a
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
