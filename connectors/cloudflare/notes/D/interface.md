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
  It asks once more after it has read the present state, because a stop can arrive during that reading.
- A lost answer is settled by reading. If nothing is visible, the job fails, stays listed as unresolved and keeps the
  environment, because the command may still arrive.
- One job owns an environment. The owner lines form a chain, and each job's receipt names its line. If a line is missing,
  nobody gets the environment. Only an approval that names this job in `recovers` can hand the environment over.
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
- A plan that validation refuses arrives as `denied/policy_denied`, and as `stale/source_changed` only when the account
  moved on and a new plan can help. `cf_validate` lists the blockers.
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

## What exists, and what is in it

The provider lists its versions but does not say what is in them. `joinInventory` in `release/evidence.ts` therefore joins
two sources: Session C's scan says what exists and what serves, and the connector's own record of each upload says what a
version holds (bundle, configuration, bindings, database positions, origin of the secrets, commit).

- `versions(ref)` runs from the newest version to the first one without a record, and stops there. `gaps(ref)` says why.
- A plan to deploy or roll back is refused with `version_evidence_missing` while a version in use, the target or one in
  between has no record. An incomplete read, two versions with one number, a record of another Worker and a commit that
  contradicts the provider all count as no record.
- Fields that the scan does not hold are left out, and `evidencePreflight` refuses a setting that depends on one
  (`state_not_observed`). A snapshot that is too old, or from the future, is refused as `inventory_stale`.
- `contradicted: true` on a record means that the running version answered as another release than the one uploaded. Show
  its bundle and bindings as a claim, not as a fact.
- For a version from before this connector, `reviewedEvidence` takes a full comparison with a reviewed build. A partial
  comparison is refused.

A host uses it like this: `planInventory` of Session C, `joinInventory` around it, `versionEvidence` of `ReleaseBook` as
the source of records, and `evidencePreflight` beside the other checks.

Creating a resource cannot be planned this way yet. Session C refuses a handle that nobody assigned, and there is no
handle for what does not exist. `cf_apply` refuses creations anyway.

## Rehearse a stored build

`rehearseBuild` in `release/certification/build.ts` reads the folder that GeFi's `verify` job stores. It compares every
byte with the manifest, plans the release and carries it out in memory. Then it ends the process at every receipt, once
before and once after it is stored, and at last goes back to the version before. It starts no process and runs no Wrangler.
Regional siblings that share a file have a target each: `{ "api-eu": "eu", "api-us": "us", api: "prod" }`.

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
| `version_evidence_missing` | Nobody can show what a version holds | Compare it with a reviewed build, or correct forward |
| `migration_state_unknown` | Nobody read which migrations ran. That is not the same as none | Give the scan the ledger export |
| `running_code_incompatible` | A file removes or renames what the serving code needs | See the limit below |
| `state_not_observed`, `inventory_stale` | The snapshot lacks a field or is too old | Scan again |
| `still_in_use` | The resource is bound by name elsewhere | Change its users first |
| `route_too_broad`, `dns_loop` | A route for all hosts, or a record that points at itself | Correct the request |
| `stale_base`, `remote_changed` | Somebody changed the resource | Read again and make a new plan |
| `release_in_progress` | Another job owns the environment | Finish that job, or recover it |
| `effect_not_observed` | The answer was lost and nothing is visible | A person looks at the provider before anything else |
| `effect_not_visible` | A secret may or may not have been rotated | Rotate again with a new vault version |
| `migration_partial` | Some migration files were applied | Decide between a new plan for the rest and the tested restore |
| `restore_not_tested` | No tested restore of this exact state | Test one first, also in development |
| `schema_incompatible` | The old code does not fit the present schema | Correct forward |
| `lifecycle_incompatible`, `lifecycle_deploy_not_registered` | A Durable Object lifecycle change is in the way | Correct forward. There is no force flag |
| `secret_changed_since` | A secret changed after the wanted version | Correct forward. There is no force flag |
| `artifact_differs` | The plan is not what the verified build says, bindings included | Compose the plan from the build |
| `upload_setting_unsupported` | The configuration wants something that a version does not carry: another `observability` or `logpush` than the Worker has, a queue consumer, `placement`, `limits` or `assets` | Change it on its own first |
| `config_unsupported` | A setting or a field of a binding that the reader does not know, such as `jurisdiction`, `entrypoint` or `script_name` | Leave it out, or extend the reader after a review |
| `binding_differs` | The configuration names one database and has the ID of another | Correct it in the product repository |
| `migration_statement_unknown`, `migration_unreadable` | The effect of a file cannot be judged, for instance because a table is named as a string | Write the statement plainly |
| `binding_placeholder` | The configuration still has a placeholder instead of an ID | Fill it in the product repository |
| `journal_damaged` | A receipt is not what was written | Stop. Keep the files for investigation |
| `restore_not_reconciled` | The release store was put back, and nobody has shown yet that it fits. The tools answer `unavailable/dependency_failed` | See [restore.md](restore.md) |
| `plan_from_before_restore` | The plan is older than the last opening after a restore | Make a new plan |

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
- A migration that removes or renames something is refused while code built for an earlier position serves. A release is
  refused while the database is behind it. So the last step of an expand and contract change cannot be done here: GeFi's
  manifest has no field with which a build could say that it no longer needs the old form.
- The ID of a database is compared only when the host gives it to `composeRelease`. The upload takes its bindings over from
  the version in use, so another ID in the configuration has no effect.
- Removing a Worker with Durable Objects needs the same tested copy as removing a database. This connector has no way to
  make such a copy.
- Two routes with overlapping patterns are not noticed, because `Inventory` cannot list all routes.
- A change of Worker settings sends the fields it covers. Cloudflare's documentation does not say whether a nested field
  that is left out, such as `head_sampling_rate`, is kept. The readback sees covered fields only. An isolated lab has to
  settle this first.
- `FileStore` needs a local file system with hard links and one host.
