# Security boundary of the Cloudflare connector

Session B owns `identity/`, `policy/`, `audit/` and `posture/`. This page says how to use them, what they stop and
what they do not stop. Everything here was run against synthetic data (`integration: mock`). No Cloudflare account,
token or network was used.

## The path of a request

```
agent JSON ──> Gate.invoke
  1. closed schema: no field for an actor, a token, a URL, a limit or an approval text
  2. one transaction: halt, epoch, profile, caller, reference, operation, plan, approval, budget ──> attempt "reserved"
  3. for a change: read the present state with the reader credential
  4. lease the credential of exactly one role and check it
  5. one transaction: everything that may have changed since 2, and the state ──> attempt "dispatched"
  6. provider call
  7. search the answer for the credential, cut it down to named fields, check the authority once more
  8. one transaction: outcome, cost, evidence digest ──> attempt ends
agent <── status, reason code, redacted data marked as untrusted
```

A refusal in 1 or 2 contacts nobody. A record is written before the effect, so an effect without a record cannot
happen. If the record cannot be written, nothing runs.

## Two ways in

| Entry | Covers | State |
|---|---|---|
| `Gate.invoke` | Reads and changes, in this policy's own request format | Complete against a mock provider |
| `ConnectorAuthority.ports` | All 18 tools, through Session A's `createConnector().invoke` | Complete for the operations below, against a mock transport |

**Session A's ports.** `policy/connector.ts` implements `PolicyPort`, `JournalPort`, `BudgetPort`, `CredentialPort`,
`RedactorPort` and `ReplayPort`. The host passes `authority.contextFor(caller, …)` to `createHostContext`. A context from
elsewhere, or one that was changed, is refused. Both registers must name the same permission for an operation, or it is
left out.

- **Repeats:** the same call again gets the recorded answer. It never gets a credential, even if the replay store is lost.
- **Every tool is decided when it is called.** What `cf_capabilities` lists gives no permission, and a tool that it leaves
  out is refused in the same way.

| Tools | What the policy asks for |
|---|---|
| `cf_search`, `cf_list`, `cf_inspect`, `cf_worker_source` | The read operation for that kind. Source needs `sensitive`. |
| `cf_metrics`, `cf_health`, `cf_events` | A grant of their own. A GraphQL query must ask for exactly one dataset, filtered to the caller's resources. |
| `cf_cost` | A grant. Session A's register holds the billing reads back, so nothing is sent. |
| `cf_verify_identity` | A grant for the account. |
| `cf_capabilities` | A listed caller. |
| `cf_assess` | A caller with `sensitive`. |
| `cf_incident` | A caller that may ask for a change. `submit` is refused: it writes to GitHub, and no approval covers that. |
| `cf_plan`, `cf_validate` | A caller that may ask for that change. Neither changes anything. |
| `cf_deploy`, `cf_apply`, `cf_rollback` | A plan and a person's approval, as below. |
| `cf_job` | `status`: a job of the caller's own project and environment. `stop`: the caller that the release belongs to. |

The policy has handlers for `cf_job`, for `cf_assess` when the host gives it a store of snapshots, and `authority.look` for
the deployments of one Worker. Sessions C, D and E own the others. A tool without a handler answers with an error.

## Releases, step by step

A plan `gefi.cloudflare.plan.v2` (`policy/documents.ts`) lists every request in its order. A person approves that list.
Nobody can add a step or a state afterwards: the next one always comes from the approved plan.

Each step is bound to: caller, project, environment, resource, registered operation, the state before it, the digest of
the exact body, the artifact, the policy epoch, an end time and a cost limit.

1. The first call reserves the release, in one transaction: environment, resource, approval and cost.
2. Every call does the next step. The policy reads the state from the provider's own answer, in the same call. The
   handler's word for it is not enough. Then it compares the step with the bytes of the request that is about to leave,
   and records it as sent. Only then does the request go.
3. A deployment or a setting is done when a new read shows the approved result. An upload is done when it has a version.
4. The last step ends the release and uses up the approval.

| Rule | Detail |
|---|---|
| Several Workers | One approval for each. The host lets the policy look at every Worker with `authority.look`, and then calls `authority.reserveRelease`. It takes all parts or none. A look counts for two minutes there, and for 15 seconds when a change is sent. |
| Order | A part waits for the ones in its `depends_on`. |
| Stop | A withdrawn approval or person, an ended time, a halt, a refusal or an unknown result of one part stops all parts. |
| One at a time | One release holds an environment. If it stopped after it had changed something, it keeps the environment. Nothing else starts while one of its steps is on its way. |
| Way back | A new plan with an approval of its own. `recovers` names the stopped release, or the newest one if that is done. A rollback names its version. The repair keeps the environment closed until it is done. If it fails, the next one names the repair. |
| Give up | An operator signs `gefi.cloudflare.release-closure.v1`. |

**No clear answer.** The step stays `unknown` and is never sent again. A minute after its deadline, an ordinary look
settles a deployment or a setting if it shows the wanted state. It settles a deployment as not applied only if the newest
deployment is still the one from before: otherwise somebody may have undone the change. Everything else, and every upload
without an answer, needs a resolution that an operator signs.

**The handler's answer.** A change is only reported as done if this call sent something and all of it is known to be done.
A rollback may also answer that it sent nothing, with its blockers.

**Settings** are compared by the fields that they cover, in the format of Session D's `settingDigest`. The list is
`SETTINGS` in `policy/state.ts`. The body has to set exactly these fields.

**Settings that a change leaves out.** Cloudflare's documentation does not say whether a PATCH keeps the nested fields
that it does not name, for example the sampling rate beside `observability.enabled`. So the policy decides from the state
that it read itself:

- If something is set beside the fields of the change, the change is refused. The caller sees `operation_denied`. The
  audit event is `update_ambiguous` and names the paths in `left_out`. A body that names
  such a field is refused too, because the state it leads to is unknown. So the connector cannot update a Worker with a
  sampling rate, or a paused queue, until the field is in `SETTINGS` here and in Session D's `settingDigest`. A person
  has to change that resource.
- For KV namespaces and routes the update is a PUT, so this also counts for the fields at the top.
- After the change, the policy compares everything that the change does not cover with its state from before. If it
  moved, the step stays unknown (`step_side_effect`), and a person has to look.

**Plans of version 1** have one state for the whole plan. They work only in dev and never for a rollback. For them, the
policy trusts the state digest that the handler gives.

**Reads** send no body, apart from GraphQL and the one schema query in `SCHEMA_QUERIES`. The database endpoint would run
any other statement too.

**What a host must do**

- Pass `authority.watch(transport)` as the transport. Without it the policy sees no state and refuses every step.
- Call `ledger.recover()` at start. Later, a look at a resource does the same for that resource.
- Put `authority.handlers.cf_job` before any other handler of that tool, so that a stop reaches the ledger.

**For other sessions**

- **Host:** authenticate the caller first. Keep signing keys, the reference key and the cursor key out of agent
  processes.
- **D (plans):** `StepPlan` in `policy/documents.ts` is the shape that an approval is bound to. Tell Session B before a
  covered setting changes.
- **Adapters for `Gate`:** implement `Provider`. Report `refused` only when the provider certainly changed nothing. Send
  the plan's expected state as a condition where the provider's API has one.
- **Session 04:** `audit/register.ts` stands in for the trust register of PR 90. See the request in
  [handoff](handoff.md).

In the terms of model#48: `authorize` is steps 2 to 5, `redact` is step 7 and `journal` is the audit part of 2, 5 and 8.

## Who may do what

- A **profile** covers one project and one environment. It lists each resource by provider ID. An issuer signs it. The
  issuer, the callers and the reviewers must be different identities. A caller belongs to one project.
- Projects may share an account or a zone. A resource, a vault handle or a caller in two projects is refused.
- A **reference** is a keyed digest over project, environment and resource. A foreign one, an invented one and an
  encoded one get the same answer.
- **Labels** are only for people. Nothing is looked up by a label.
- Every change needs its own **approval** by a person who is listed as reviewer. This is stricter than model#59, which
  would let some changes in dev pass without one. Relaxing it is a decision for the owner.
- An approval binds caller, task, project, environment, profile, operation, resource, expected state, plan, artifact,
  cost, epoch, times and nonce. It works for one release, for at most an hour. It is used up when that is reserved, also
  when its first step is then refused.
- There are four **credential roles**: reader, dev writer, sensitive writer, destructive. A planner has none, because
  planning needs only the reader. A credential that holds more than its role may have is refused, not trimmed.
- One request changes one resource. A release of several has one approval for each, all in one project and environment.

## Credentials

Everything here is an adapter on the host's side. It was tested with made-up secrets in a local file only.

| Part | What it does |
|---|---|
| `LocalVault` in `identity/store.ts` | Keeps each generation sealed with AES-256-GCM. A generation goes `staged`, `current`, `retiring`, `withdrawn`, and never back. It takes synthetic secrets only. |
| `Lifecycle.admit` in `identity/rotation.ts` | Asks what a new token may really do before it is used. If that differs from its record, it is thrown away and the old one stays. The old one overlaps for a minute, which is longer than any request may take. A request or a change that has begun ends with the generation it began with. A new one gets the new generation. |
| `Lifecycle.recheck` and `due` | Look at the current tokens again, and name those that end soon. One that holds more or less than recorded is erased. A missing answer, or a part of one, erases nothing. A credential whose last check is older than a day is refused. |
| `Lifecycle.revoke` and `confirm` | Withdraw a generation in the register first, then ask the provider. Until the provider agrees, it is listed as unconfirmed. |

A real host has to implement `TokenAdmin` and `Vault`. Neither exists here, and no real vault was contacted.

## Receipts, checkpoints and public keys

- **Receipt** (`audit/receipt.ts`): a signed statement about one attempt. Anyone with the host's public key can check it,
  also against an exported chain. It shows what this host recorded, not what the provider did.
- **Checkpoint** (`audit/checkpoint.ts`): a signed line with the heads of all chains, appended to a file of its own.
  `examine` compares the ledger with it and says `damaged`, `rewritten`, `cut`, `missing`, `unprotected` or `unreadable`.
  Several processes may write it, and the register too. A lock beside the file (`.lock`) puts them in order.
  Keep the head of that file somewhere else: whoever can replace both files and that head is not noticed.
- **Agreement** (`disagreements` in `audit/review.ts`): names every approval, attempt, release, step, profile, halt, epoch,
  claim, withdrawal, cost or daily count of calls in the tables that the chains or the register do not show. A chain can be whole
  while an approval was set back to unused. `Gate` and `ConnectorAuthority` therefore compare once when they start and refuse
  such a ledger with `integrity_failed`, and `backUp` does the same. An edit while they run is found by the next start, by
  `examine` or by a backup. Events of an older ledger do not name a claim's key or a release's content. Those are only counted.
- **Archive** (`audit/archive.ts`): a folder with every chain, the checkpoints and a signed list of its files. `makeArchive`
  returns a digest. Note it elsewhere. `checkArchive` needs the folder and the public key, and no ledger. `checkArchives` takes
  a row of them with the noted digest of the last one, and checks that they follow each other without a gap.
  `python -m gefi_model.policy.archive FOLDER KEY_ID PUBLIC_KEY_HEX NOTED_DIGEST` does the same with other code.
  An archive holds digests, names and references, and no evidence bodies. Keep it as private as the ledger.
- **An anchor outside the host** is not decided, and nothing was set up. Options are compared [below](#where-an-anchor-could-live).
- **Move away from shared secrets**: add an `ed25519` key for each person beside the old one, then begin with
  `new Keyring(keys, { publicOnly: true })`. It refuses to start while a shared secret is left. `Keyring.shared` lists
  them. No new package is needed. Python reads the same signatures (`src/gefi_model/policy/signing.py`).

## Where an anchor could live

A noted head only helps if whoever controls the host cannot replace the note. What has to leave the host is small: the digest of
the newest checkpoint, its number and its time. `Checkpoints` and `checkArchives` already take such a noted digest, so none of
these options needs another format. This is a comparison on paper. No service was contacted or created.

| Option | What it stops | What it does not stop, or costs |
|---|---|---|
| A person notes the digest after each release or day | A host that rewrites its past before that note | Work, and forgotten days. This is what the runbook asks for today |
| A second machine that only accepts new lines, run by someone else | The same, without a person | Two administrators who work together. One more machine to run |
| R2 with [bucket locks](https://developers.cloudflare.com/r2/buckets/bucket-locks/) | Overwriting and deleting while a rule is active | Whoever may edit the bucket can remove the rule. In the project's own account that may be the same person or token. It needs another account |
| Object storage whose retention nobody can shorten, not even its owner | The same, also against its administrator | Another provider, cost, and a mistake that stays for the whole retention time |
| A time stamp by an outside authority (RFC 3161) | A digest that is dated earlier than it existed | It proves age, not completeness. The stamps must be kept, and a gap in them is the only sign of a cut |
| A public transparency log | A quiet rewrite, for everybody to see | It shows the public when and how often this system works, for ever |

**Proposal for the owner:** begin with a second party that notes the digest once a day and after each release. Then use an archive
in an account that the connector's tokens and administrators cannot reach. Decide who alerts when the daily digest is missing,
because a host that stops sending looks the same as one that hides something. Whichever option is chosen, only the digest leaves.

## Example

A synthetic transcript from `tests/B/gate.test.ts`. References are shortened.

```
> {"operation":"inspect","kind":"worker","ref":"ref_5b1c…","profile":"demo-gefi","environment":"dev", …}
< {"status":"ok","trust":"untrusted_data","data":{"state":"active","bindings":[{"name":"JOBS","type":"queue","queue":"ref_90ae…"}]},"redaction":{"dropped":1, …}}

> the same request with a reference of demo-two
< {"status":"denied","reason":"resource_unknown","data":null}          provider calls: 0

> {"operation":"deploy", …, "approval_id":"self-made"}                 the model wrote this approval itself
< {"status":"denied","reason":"approval_required","data":null}         provider calls: 0
```

## When something goes wrong

| You see | It means | Do |
|---|---|---|
| `unknown_effect` | The change was sent and no clear answer came back. The resource is blocked. | Wait a minute after the deadline, then `gate.reconcile(attempt)`. It reads and never sends again. |
| `unresolved` from `reconcile` | The state is neither the old nor the wanted one. | A person looks at the provider. An operator signs `gefi.cloudflare.resolution.v1`. |
| `state_changed` | Someone changed the resource after the plan. | Make a new plan and get a new approval. |
| `withheld` with `integrity_failed` | The answer contained the credential. | Withdraw that credential generation and rotate it. |
| `credential_*`, `permission_*` | The credential does not fit. | Fix it in the vault. There is no fallback. |
| Attempts stay open after a crash | The process stopped in the middle. | `ledger.recover()` at start. Unsent work is cancelled, sent changes become unknown. |

In a release, the audit chain holds the exact code. The caller only sees a general one.

| Code | It means | Do |
|---|---|---|
| `release_not_reserved` | A release of several parts was not reserved. | Look at every Worker, then `reserveRelease`. |
| `observation_missing` | The policy did not see the state in this call, or it saw it too long ago. | Read first, then send. |
| `step_mismatch` | The request is not the next approved step. | Fix the handler. Nothing was sent. |
| `environment_busy` | Another release holds the environment. | Finish it, repair it with `recovers`, or close it. |
| `recovery_incomplete` | The repair leaves out a resource that the stopped release had changed. | Plan it for all of them. |
| `release_stopped` | The release is over. | Make a new plan. |

**Emergency.** `ledger.engageHalt()` stops everything and needs no key. `OperatorActions.withdraw` removes a caller,
a profile, an approval or a credential generation for good, also during a halt. `OperatorActions.release` needs an
operator's signature that names this halt. It raises the epoch, so every profile must be activated and every approval
given again.

**Backup and restore.** `backUp` returns a digest. Keep it, and the head of the register, outside the backup. `restore`
needs both and a path that does not exist. The result is halted, with every withdrawal applied again. Budgets and
attempts from after the backup are lost: compare with the provider's audit log before you release the halt.

**A ledger of another version.** The ledger refuses a file whose tables differ from its own. `ledgerFormat(file)` in
`audit/migrate.ts` tells whether it is the version before (`wave-4`), `current`, `unknown`, which may be damage, or `unreadable`.
`migrate` copies a file of the version before into a new one, and only when it is asked to. The old file stays as it is.
The new one is halted, its epoch is raised, and work that was running ends as after a crash. Nothing else is migrated.

**A line that was cut short.** If a process dies while it writes to the register or the checkpoints, the last line can be
incomplete. Reading refuses such a file. `dropUnfinished(path, read)` puts the cut line into a file of its own and keeps
the rest, if the rest is valid. It never removes a whole line.

**A clock that jumps.** `boundedClock` in `policy/clock.ts` compares the wall clock with the time that has passed since
the start. If they disagree by more than its limit, it has no answer any more until the process starts again. Then every
request is refused with `clock_moved_backwards`. A halt, a withdrawal and the end of running work are still recorded.

**Time never goes back in a ledger.** A refusal undoes its work and keeps its time, also above the cap for refusals and
after a restart. So an approval that was refused as expired does not work again when the clock is set back. The last look
before data leaves keeps its time when it refuses. If it lets the attempt go on, it writes nothing, and the next decision
keeps the time.

Before this, a refusal lost its time. When such a ledger is opened, the time is taken from its events. Refusals above the
cap left none, and only their day is known, so an approval that expired on that day could still work once if the clock was
set back too. Halt and release a ledger with such refusals: the epoch then ends every older approval.

**Escalate** to the project owner for a new reviewer, a wider profile or a lasting exception. This code has no way to
grant any of these itself.

**Rollback** of this change: remove `connectors/cloudflare/{identity,policy,audit,posture,tests/B,notes/B}`. Nothing
else in the repository uses it.

## What it does not stop

- **A provider adapter that lies.** It holds the secret while it runs. The gate can check its answer, not its traffic.
- **Someone who controls the host process, the ledger file and the noted heads together.**
- **An HMAC key holder.** Whoever can verify with HMAC can also sign. Use an `ed25519` key for reviewers outside tests:
  the gate then holds only the public half.
- **A credential split over several fields or answers, or encoded in an unusual way.** The search covers the plain
  text, hex, URL and Base64 forms, reversed text and hidden characters.
- **Provider-side races.** A change between the state check and the provider call can only be stopped by a condition in
  the provider's own API. The adapter should send one where it exists.
- **Text that persuades.** Redacted text is marked as data and cut down, but an agent still reads it. What it asks for
  goes through the same gate.

## Posture checks

`assess` takes an observed snapshot and the owner's expectation and returns judgments and findings. It has no network
access and refuses references of other projects. It never tests an address.

- A rule **passes** only when its section was read completely and every item could be judged. No entitlement, no access
  or an unread page gives `not_assessed`.
- A fault that was seen counts, even in a partly read section. Something missing counts only in a complete one.
- An **exception** covers one subject of one rule at one resource until a date. The finding stays visible.
- `compare` calls a finding `fixed` only when the same rule version and the same expectation could judge it again.
- A proposal has a digest and always needs a person. It is not a plan and cannot be executed.
- A finding has a severity, a confidence, the digests of its evidence and what must be true before a remedy. The answer
  also says how much of each section was read. A rule that needs two sections is only as complete as the weaker one.
- The rules cover DNS exposure, origin leaks and dangling names, TLS, WAF coverage and reach, Access policies, their order and reach, API Shield,
  bindings to other projects, credentials, public storage, residency, inherited settings and package advisories.
- Agents ask with `cf_assess`. It takes two digests, and the host's store must return exactly those documents.
- WAF expressions are not interpreted. A rule whose hosts are not known gives `not_assessed` for the hosts it could affect.

**From Session C's inventory.** `assessInventory` in `posture/from-inventory.ts` takes a snapshot that `cf_discovery` made.
It checks its digest, project, environment and plane, and uses the time of its oldest read. What the inventory does not
record is `null`, and what cannot be shown lowers the coverage of its section and is counted in `source.omitted`.

| The inventory of `main` does not record | So this stays `not_assessed` |
|---|---|
| Hosts of WAF rules | `waf-coverage`, when a rule could apply |
| HSTS, days left on a certificate | part of `tls-policy` |
| `preview_urls` of a Worker, the public address, domains and CORS of a bucket | part of `worker-bindings`, `storage-public`, `storage-cors` |
| Whether the target of a DNS record exists | `dns-dangling` |
| Which method an Access policy requires | the second factor in `access-policy` |
| Operations that API Shield found but nobody saved | `api-shield` |
| Tokens, environments, packages | their rules |

**When the reader of [PR 160](https://github.com/GenerativeFinance/model/pull/160) is there**, these fields are used. One that is absent stays `null`.

| Field of the inventory | Here | Stays open |
|---|---|---|
| `zone.hsts` | `hsts`. An age of zero counts as off. | No age |
| `worker.preview_urls`, `workers_dev` | the same | |
| `r2_bucket.public_address` | `dev_url` | |
| `r2_bucket.public_domains` and its `hosts` links | `custom_domains`, only when the number fits the names | A domain in a zone that nobody granted. The bucket is public, and `storage-public` then says `not_assessed`, not that all is well. |
| `r2_bucket.cors` | `none`, `listed` or `any`. One rule for everybody decides. | A pattern. It can mean the project's names or everybody's. |
| `security_policy.scopes` | `all`, or the names after `hosts:` | `within:`, because the rule sees only some requests, and `unlisted` |
| Links `points_to` | `missing` or `owned` | Any other state |

This was tried once with that reader and a simulated account at `6700760a80b87e1c68228404057e1ba8071e9dd2`. All seven arrived.

**What was not available.** `unavailable(snapshot, source)` in `posture/unavailable.ts` lists each section and value that
the inventory does not have, with the rules that need it. `conclusion(assessment, missing)` says `clean` only when
every rule passed. Without findings but with gaps it says `not_established`, and `may_hide` names the worst severity that
the gaps could hide.

**One converter.** `posture/from-inventory.ts` is the canonical way from an inventory to a snapshot. Sessions C and F each still
have one of their own. `tests/B/parity/posture.v1.json` compares all three on 52 invented accounts for two projects: full, partial,
denied, revoked and stale. Its SHA-256 is `1461a3b0a766d09ad8e40f46ff56cc4dd64b434091f8f18136e66e88fc7bcd05`. The file holds no code, so C and F can run it against their own callers.

The author of the rules named the cases, recorded what the canonical converter gives, and read each answer against its name.
Independent labels are `not_run`. In each scope:

| Compared with the canonical one | `inventory/posture.ts` (C) | `mcp/evidence.ts` (F) |
|---|---|---|
| Equivalent: the same findings, and no rule that passes only there | 39 | 41 |
| Stricter: a finding is lost, and its rule stays open | 9 | 8 |
| Unsupported: `workers_dev` is never read, and is given as unknown | 1 | 0 |
| Defect | 3 | 3 |

The defects, for their owners to end by the migration:

- **Both** ignore that a required group narrows "everybody", which gives a false critical finding.
- **Both** ignore the duration of an Access policy, which comes before that of its application. A session of weeks is not reported.
- **C** drops the seconds of a duration, so `24h0m30s` counts as 24 hours.
- **F** drops a ruleset of an unknown phase without a count. `waf-coverage` and `waf-log-only` then pass.

| Field of the snapshot | From the inventory | Before the migration |
|---|---|---|
| Names of account and zones | `InventoryNames`, from the host's scope | C and F: `Scope` |
| `ref` | `References.all(profile)`, matched by `refFor` | C: `HandleBinding[]`. F: `ResourceBinding[]` |
| `ref` of something in a granted zone that the profile does not list | the zone's own reference | left out and counted |
| Omissions | `source.omitted`: section, reason, count | C: `left_out`. F: `leftOut`. Neither has a reason. |
| Coverage | `complete` when every read is complete and nothing is left out. An unread value is `null` in its item. | C: `tls`, `waf`, `workers` and `storage` are always partial |
| WAF effects | `skips`, `log_only` | C: the same. F: always unknown |
| Second factor | `null` only when a method is required | C: `null` when anything is required. F: always `null` |
| `certificate_days`, `dns_only_enforced` | no source: `null` | the same |
| `target`, `hsts`, `hosts`, `preview_urls`, `dev_url`, `custom_domains`, `cors` | from the reader of PR 160, otherwise `null` or `unknown` | always `null` or `unknown` |

Order of the migration: C changes its callers (#65) and runs the fixture, F changes `cf_assess` (#79) and runs it, B runs both on one
temporary checkout, and then each owner removes its converter. `tests/B/parity.test.ts` works before and after: it takes each
converter as it finds it. A new difference fails there, and a consumer that uses the canonical converter may only tighten it.

The joint run, with all open branches of 2026-12-27: C's converter is gone and F uses the canonical one, so the defects above are
gone too. The run found a new one in what F adds, a false critical finding for a project's own database. It is repaired at
`9e7c495ee`, and the parity check passes there completely.

On one shared machine the canonical converter needed 5.6 ms (p95) for 100 records and 82 ms for 1,000, with a
peak of 111 and 166 MB for the whole process.

**Relations between records and what protects a host.** `access-reach` fails when a host behind Access can be reached past the proxy,
also when the owner lists the name as DNS only. `dns-dangling` covers `CNAME`, `NS`, `MX` and `SRV`. `storage-public` also reports a
domain of a listed public bucket that nobody listed. Without the reader of PR 160 the
inventory does not say whether a target exists or which domains a bucket has, and the last two stay `not_assessed`.

**Before anyone acts on a finding** (`posture/review.ts`): `validate` runs the rules again on the same evidence, so an
edited or invented finding is refused. `problems` groups findings that one change would end, worst first, and drops none.
`once` marks what was only inferred from a single look.
