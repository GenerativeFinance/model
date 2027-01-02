# Runbook

How to run, stop, back up and restore the local assistant. It covers one host, one owner and two repositories:
`GenerativeFinance/model`, and `GenerativeFinance/gefi` read-only.

**Nothing here is approved for production.** There are no approved operating limits, no signing keys and no certified
runtime. Until a person provides them, `ops status` cannot report `ready`, and that is correct.

## What lies where

| Folder | Holds | In a backup |
|---|---|---|
| State | `authority` (grants, halt, audit), `events` (runs and costs), `runs`, `controller`, knowledge stores | Yes |
| Trust | The register of withdrawals and policy epochs | **Never** |
| Your own note | Newest register head, audit head, event head, policy epoch, manifest digest of each backup | Never |

Keep the three in different places. The state folder and backups are refused inside a Git worktree. Set
`GEFI_MODEL_STATE_DIR` or pass `--state`, because the default lies in the working directory.

The note can be paper. It is needed because a register whose last entries were cut off looks complete on its own.
Update it whenever a command prints `trust_head` or `note_elsewhere`.

Backups are **not encrypted**. They can hold unpublished patches and research text. Keep them on an encrypted disk of the
same owner. Held-out evaluation data, keys and model weights are refused.

### `private_state_unsafe`

The ledgers of grants, events, withdrawals and runs open only if nobody else can read or replace them. `detail.why` names
the reason. Nothing was changed, and there is no automatic repair: who could read a file until now is for you to judge.

| `why` | Do this |
|---|---|
| Others have rights to it, or can enter the folder | Look at what lies there and who has accounts. Then `chmod 700` the folder and `chmod 600` the file |
| Others can replace a folder on the way | Move the state to a folder whose parents belong to you or root |
| It is a link, or it has a second name | Find out who made it. Use the real folder, or remove the second name |
| A journal is there without its database | The database was moved or deleted. Restore a backup into a new folder. Keep the journal |
| The database is gone or was replaced | Stop. Compare with the audit head in your note |

Files from earlier versions have the right mode. A copy that you made by hand often has not.

## First setup

```bash
uv sync --frozen
```

```bash
uv run gefi-model ops drill
```

```bash
uv run gefi-model ops init --state ~/gefi-model/state --trust ~/gefi-model-trust
```

```bash
uv run gefi-model ops authority-drill
```

Both drills must print `"ok":true`. The new state is halted.

```bash
uv run gefi-model ops status --state ~/gefi-model/state --trust ~/gefi-model-trust --trust-head none
```

| Mode | Meaning |
|---|---|
| `ready` | Every check is ok. Runs may start |
| `read_only` | State is sound, but something else is missing: halt, limits, runtime, a silent worker, space. A person may read stored state. The broker refuses every agent request while halted |
| `stopped` | State cannot be trusted. Do not read from it. Restore |

A check that could not run counts as failed.

Record the `note_elsewhere` values independently. On the next check, supply `--audit-head`, `--audit-time` and
`--event-head` from that note. The audit head and time come from one verified snapshot. The time is the authority floor in
Unix seconds, so it also catches a rollback of a recorded observation that had no audit row. A mismatched authority
checkpoint stops the state and prevents the command from issuing a replacement note. After an approved restore or
retention run, record the new values.

## Limits and cost

`OpsLimits` has no defaults. An operator signs exact values: tries per task, machine time and hosted spending per day,
silence before a worker counts as lost, retention, state size and an expiry date. Unsigned or expired limits stop new runs.

- A run reserves its maximum when it starts. A lost run counts with its whole reservation.
- Hosted use needs a named approval. If a hosted run ends without a known price, further hosted runs stop.
- The scorecard never estimates. Unmeasured energy, time or price appears as missing, and the cost per accepted task is
  then empty. With no accepted task it is empty as well.
- One task has one final decision, so retries never count an accepted task twice.
- If the clock jumped far ahead and an event was written, every later start is refused with `limits_expired`, while the
  status still calls the limits ok. Correct the clock, then restore the last backup from before the jump.
- If the clock is behind, the emergency halt and a revocation still work, and new work is refused with
  `clock_moved_backwards`. Halt first if you are not sure. Then correct the clock. Nothing resumes by itself.
- Being refused does not make a moment not have happened. If the clock was far ahead while anybody asked, new work is
  refused until the right time passes that moment. No command lowers it. Correct the clock, then restore the last backup
  from before the jump.
- A ledger of an earlier version may halt at its first start and show a row `adopt_time_floor` with
  `refusals_without_time`. It refused more than 1024 requests that no grant paid for, and their times are lost. Check the
  clock, then release the halt and issue new grants.

- Startup replays all authority rows. The benchmark includes synthetic grants, charged denials, approvals, redeemed tickets,
  revocations and halts. Run it in a new private folder outside any Git worktree:

```bash
PYTHONPATH=tests uv run python -m isolation.audit_load make /tmp/audit-load 1000 10000 100000
```

```bash
PYTHONPATH=tests uv run python -m isolation.audit_load measure /tmp/audit-load
```

On a shared Linux runner, main and the follow-up verifier returned the same head for each mock ledger. The cap applies
to a single record supplied by SQLite during replay, while the verifier retains compact state per grant and approval.

| Audit events | Startup on main / follow-up | Warm replay on main / follow-up | Follow-up added peak RSS | Database |
| ---: | ---: | ---: | ---: | ---: |
| 1,002 | 0.020 / 0.023 s | 0.016 / 0.019 s | 1.2 MiB | 0.8 MB |
| 10,015 | 0.174 / 0.189 s | 0.144 / 0.182 s | 3.5 MiB | 7.6 MB |
| 100,009 | 1.637 / 1.926 s | 1.744 / 1.915 s | 12.6 MiB | 75.7 MB |

These are single offline runs against model main `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476`. The follow-up
does additional grant and projection checks. Storage is the same in both runs.

```bash
uv run gefi-model ops scorecard --state ~/gefi-model/state --rates rates.json
```

Events have no field for free text, and values shaped like credentials are refused.

## Incident: stop first

```bash
uv run gefi-model ops halt --state ~/gefi-model/state
```

This needs no key and no register. It halts the authority ledger, which refuses every later request, and closes all open
runs. A supervisor that polls the ledger stops its guest. The command itself ends no process, so check that none is left.

Then find out why before you resume. Copy the state folder for the investigation. Do not repair a database by hand: a
changed row breaks the chain, and a changed table no longer agrees with it. Both are refused with `chain_broken` or
`ledger_integrity_failed`.

**Two operators.** Each release names one halt. The first one counts, and the second is refused with `halt_release_invalid`.
An old release does not end a later halt. A run that was reserved before the halt stays void, because the epoch moved.

**The runner's journal.** If the supervisor stops with `ledger_integrity_failed`, do not adopt the journal by reflex. A
chain that was removed looks like a journal from before the chain. Compare it with the head that you noted. Only then may an
operator open it once with `Journal(folder, adopt=True)`.

**`supervisor_busy` at the start.** Another supervisor holds this journal, or a run in it is still open and its owner may be
alive. The second case is typical of a restored copy beside the original. Look first. This command changes nothing:

```bash
uv run python -m gefi_model.runner.residue --state path/to/journal --scratch path/to/scratch
```

| Verdict | Meaning | What to do |
|---|---|---|
| `in_use` | A living process owns it | Leave it. Stop its supervisor in the normal way if it has to end |
| `abandoned` | The owner is certainly gone | Start the supervisor of that journal. It ends the run and closes it |
| `unclear` | Another journal, another container or an earlier version made it | Find out who ran it. Never delete by the name `gefi-run-*` |

If a run is `unclear` and you made sure that nobody runs it, open its journal once with `Journal(folder, adopt=True)` and close
it again. The next start recovers the run. Adopting never covers a living owner.

**On macOS** nothing here can tell when a process began, so every run that a crash left open is `unclear`, also with a test
double. Each one needs an operator as above. The runner has no guest for macOS, so only its test doubles run there.

A run has three control groups named `gefi-run-<run id>` and one folder of that name in the scratch folder. Both exist from the
start of the run until its receipt is written. Proofs use `gefi-run-proof…` and `/tmp/gefi-proof-…`, and the next proof sweeps
those of dead supervisors. A folder from an earlier version stays, because its name does not say enough about its owner.

If cleanup returns `containment_unproven` with an open run, keep the journal and scratch together. Stop the supervisor,
inspect the resources and their recorded owner, then restart that supervisor so it can finish cleanup before issuing a
receipt. The spent ticket stays spent. An unreadable process record is `unclear`. Linux group cleanup binds the process
reference and verifies membership again before signalling it. The machine prototype recovers proof machines only while
holding a matching proof directory lock. A machine with no matching proof directory needs operator inspection.

If only the workers are the problem, `Operations.sweep()` closes silent runs. A late result from them is refused.
`Operations.shutdown()` takes no new work, waits for open runs, and halts last.

## Withdraw something

Use this when rights end, a source proves wrong, or a grant must stop.

```bash
uv run gefi-model ops withdraw research source doc-17 --actor operator-1 --reason rights_ended \
  --state ~/gefi-model/state --trust ~/gefi-model-trust --trust-head HEAD
```

The register is written first and the store second. After a crash in between, the next start finishes the job. Note the
new head at once.

Withdraw through this command or `Operations.withdraw`, never only in the store. A withdrawal that bypassed the register
makes the state `stopped`, because no restore would know of it.

Old backups still contain the withdrawn text. When the text itself must go, withdraw each older backup by its manifest
digest (`withdraw backup generation DIGEST`) and delete its folder. Deleting is a manual step.

## Back up

```bash
uv run gefi-model ops backup ~/gefi-model-backups/2026-12-24 --by operator-1 --build COMMIT \
  --state ~/gefi-model/state --trust ~/gefi-model-trust --trust-head HEAD
```

Before the first backup to a disk, ask what it can promise. The command works in a private folder that it removes again:

```bash
uv run gefi-model ops probe ~/gefi-model-backups
```

`ready` is true only if every step is `available`. `unavailable` and `failed` name the step and the system's code.
`not_tried_here` lists platforms that the answer says nothing about.

All files are locked together, so the copies belong to one moment. Note `manifest_digest`: it is the only proof later
that the backup is yours. Events after the last backup are lost with the disk. How often to back up is an owner decision.

Copy the trust folder separately after every change.

## Restore

Someone other than the author of the backup should do this.

1. Get the manifest digest and the newest register head from the note, not from the disk that failed.
2. Choose a target that does not exist. Restore never overwrites.
3. Run:

```bash
uv run gefi-model ops restore ~/gefi-model-backups/2026-12-24 ~/gefi-model/state-2 --by operator-2 \
  --manifest DIGEST --trust ~/gefi-model-trust --trust-head HEAD
```

It checks identity, bytes, database integrity and audit chains, halts the copy, moves its epoch past every noted one,
and replays all withdrawals. Then it asks each store whether it still serves a withdrawn item. Only then does the folder
appear. After a refusal, a crash or a kill there is no target folder, and you can run it again. `publication_uncertain`
is the exception, see below.

| Refusal | What to do |
|---|---|
| `backup_corrupt`, `backup_identity_mismatch` | Use an older backup. Keep the bad one as evidence |
| `head_missing` | The register is incomplete. Find a newer copy of it. **Do not** use an older head to get past this |
| `backup_withdrawn` | Use another backup |
| `restore_blocked` with `store_without_adapter` | No adapter can question that knowledge store. Leave it out with `--omit NAME` and rebuild it from its sources |
| `target_not_empty` | Choose another target. Look at the one that is there before you move it |
| `target_busy` | Another run writes the same target, or something other than a file is called `.TARGET.lock`. Wait, or choose another target |
| `target_denied` | The system refused to write there. `system` says why, for example `EACCES`, `EROFS` or `ENOSPC`. Nothing was published |
| `publication_unsupported` | The file system cannot rename without replacing. Use a local disk with APFS, ext4, xfs, btrfs or tmpfs |
| `publication_uncertain` | The folder **is** in place, only the last write to disk was not confirmed. Inspect it as below. Do not delete it |

### Leftovers and uncertain results

Backup and restore work in a private folder beside the target, such as `.b1.partial-x7k2` or `.state-2.restoring-x7k2`.
A run holds its staging directory open and checks its identity before publishing or cleaning it. A directory that
appeared under a vacated name stays in place. After a kill its folder and an empty `.TARGET.lock` stay. The next run can
take the lock, and the leftovers stay available for inspection.

1. Make sure that no backup or restore is running.
2. After `publication_uncertain`: note the `manifest_digest` from the message. For a backup, restore it into a trial folder
   with that digest. For a restore, run `ops status`: it must be halted. If either check fails, use the last verified
   backup and a new target.
3. Move leftovers to a folder of your own and note where they came from. They can hold unpublished text and withdrawn
   items, so keep them on the same encrypted disk. Delete them when nobody needs them any more.

The guarantee is that of the system: `renameat2` on Linux and `renamex_np` on macOS, which refuse an existing target, and
`flock`, which ends with its process. A lock file gets its name only after it is locked, so a finished run removes the one it
made. A file of a backup, a lock file and a target that is a link are refused.

| Where | State |
|---|---|
| Linux with tmpfs and the disk of the build machine | tested, also with two processes, kills and a denied folder |
| A system that refuses the rename (`EINVAL`, `ENOSYS`, `ENOTSUP`) | simulated only |
| macOS with APFS | `unavailable`. It was never run |
| Network file systems | `unavailable`. They are not covered |

If the register is lost for good, nobody can say what was withdrawn. Start with empty knowledge stores, admit every source
again, and issue new grants.

4. Compare the receipt with your note: age of the backup, number of replayed withdrawals, epoch.
5. Run `ops status` with the new state folder. Only `halt`, and parts not yet configured, may be open.
6. An operator signs the release and calls `Operations.resume`. The command line cannot do this, because it holds no key.
   Resuming moves the epoch, so all earlier grants, approvals and tickets stay dead. Issue new ones.

A checkpoint is used only for the same inputs and only if the register has not grown since.

## Refresh the product source

1. Halt. Fetch `GenerativeFinance/gefi` into its read-only clone and choose a full commit.
2. Rebuild indexes for that commit. Do not edit an old index.
3. Issue new grants for it. Grants name one commit and never move to another.

## Prepare a virtual machine

Nothing here starts one. Check its configuration as text:

```bash
uv run gefi-model machine-review configuration.json
```

Exit code 0 allows nothing by itself. [vm-qualification.md](../policy/vm-qualification.md) lists the steps for an
authorized operator, the evidence for each, and who may sign.

## Hand over to a reviewer

Give the reviewer the exact commits, the commands, expected and observed results, and receipt digests. Say what is mock and
what was not run. The author of a change does not review it.

## Repeat the local recovery checks

```bash
uv run python tests/isolation/benchmark_supervised_ops.py
uv run pytest -q -s tests/isolation/test_publish.py -k 'competing or twenty_five or staging_cleanup'
uv run gefi-model ops drill
uv run gefi-model ops authority-drill
```

In 25 simulated overlaps on the shared Linux host, the healthy run stayed active while its peer recovered. The median
for an uninterrupted serial pair was 364.4 ms. An overlapping pair with an injected cleanup interruption and restart
took 379.4 ms median. Restart cleanup took 29.7 ms median and 103.6 ms maximum. The two journals retained 417,792 bytes
with zero simulated machines and zero scratch directories left. These timings include local fixture setup and exclude
real guest execution.

Two sets of 25 publication races each elected one publisher per target and left no orphan staging directories. A
concurrent restore test published one halted state and replayed the recorded withdrawal. The synthetic operator drill
recovered in 98 ms, replayed two withdrawals and lost one event written after the backup. These measurements establish
no recovery SLA or machine qualification.

## Roll back

- Code: check out the earlier commit and run `ops status`. A state file with another schema is refused with
  `state_schema_changed`. Restore a backup made by that code.
- Limits: sign new ones. Knowledge: withdrawals are never rolled back. Admit the item again as a new one.

## Known gaps

- `Operations.start_run` is not called by the controller yet, so caps bind only programs that use this package.
- No adapter for a knowledge store is part of this repository's main line. The command line therefore registers knowledge
  withdrawals but cannot apply them, and restores such stores only with `--omit`.
- A restored store may never have held a withdrawn item. Restore tells it anyway, and the store must then refuse a later
  import. The research store of [PR 31](https://github.com/GenerativeFinance/model/pull/31) can do so since `3b9c4f1`.
- The register and the note protect against loss and mistakes. They do not protect against someone who can change the state,
  the register and the note together.
- Names given with `--by` and `--actor` are claims.
- Times from the drill come from one machine and one small synthetic state. They promise nothing.

## Decisions for a person

Values of the limits and who signs them, cost rates, how often to back up and how long to keep backups, where the note lies,
who the second operator is, and any repository beyond the two.

## Acceptance of issue #24

| Criterion | State | Evidence |
|---|---|---|
| One accepted task counts once through retries. No accepted work gives no unit cost. Unpriced cost is missing | Met on synthetic events | `tests/isolation/test_ops.py`, first section |
| A second operator restores a known generation, and nothing revoked returns | **Open.** The procedure passes in the drill, but no second person has run it | `gefi-model ops drill` |
| Unapproved repository names are denied | Met. The scope is part of the contract | `test_only_the_two_approved_repositories_are_in_scope` |
| Corrupted backup, interrupted migration, missing audit segment, expired approval, lost runtime | Covered | `tests/isolation/test_ops.py` |
| Halt during a reserved run, wrong and competing operators, spent approval in an old backup, cut audit, lost register | Covered, synthetic | `gefi-model ops authority-drill` |
| Recovery time and data loss measured | Measured by the drill, synthetic state only | `measured` in its output |
| Energy, machine time and hosted cost of real work | Not measured. No runtime reports them yet | |
| Independent review | Not done | |

One further check was made by hand and is not in this repository. The restore was run against the research store of
[PR 31](https://github.com/GenerativeFinance/model/pull/31) at `2d75876`, with a trial adapter and synthetic claims. The
raw backup served a claim whose source was withdrawn later, and the restored store did not. At `3b9c4f1` it also refused to
import a withdrawn source that it had never held.

## Compare a machine run with its host

`gefi-model host-review` compares three documents and starts nothing. Real host evidence is **`unavailable`**: no machine
has run, and every record so far is synthetic.

| Document | Who makes it | When |
|---|---|---|
| Receipt, `gefi.model.run-receipt.v1` | The runner | At the end of the run |
| Authorization, `gefi.model.host-run-authorization.v1` | An operator, who signs it | Before the run, with a new random nonce |
| Observation, `gefi.model.host-observation.v1` | The observer that the operator named, with a key of the role `reviewer` | After the run, within an hour |

The observer reads the host with its own tools and not through the runner. The observer may be neither the operator nor the
builder. The code compares names only. That they are different people is for the operator to make sure. No command signs
either document.

```bash
uv run gefi-model host-review receipt.json --authorization authorization.json --observation observation.json \
  --keys public-keys.json --trust ~/gefi-model/trust --trust-head <head from your note> --nonces ~/gefi-model/nonces.sqlite3
```

`public-keys.json` holds `{"<key id>": {"actor": "...", "role": "operator", "ed25519": "<64 hex digits>"}}`. The command
reads no secret key. A receipt may have 4 MiB, each signed document 64 KiB.

| Verdict | Exit code | Meaning |
|---|---|---|
| `consistent` | 0 | The three agree. This qualifies nothing. A reviewer decides, see [the checklist](../policy/vm-qualification.md) |
| `pending` | 1 | The authorization or the observation is missing, and nothing else is wrong |
| `refused` | 1 | At least one check failed. `checks` names each one with its reasons |

The output holds digests and reason codes, and nothing else of the documents. If one document is a mock, or the receipt is
synthetic, the result says `integration: mock`.

- **One use.** The nonce file remembers which documents an authorization was used for. Other documents are refused with
  `nonce_reused`. The binding covers the signed authorization body as well as the receipt and observation. Extending
  the authorization or correcting an observation requires a new authorization and run. Older nonce entries stay spent.
  If they cannot be matched to the authorization under this rule, preserve the old result and use a fresh nonce for the
  next run. Keep the file with the operator, outside the runner.
- **One end.** The same file remembers the time at which an authorization was found expired, and nothing is judged by an earlier
  time later. If the clock was wrong, preserve the recorder and ask the operator to retire the affected authorizations.
- **Withdraw** a record by its digest, which is the digest of the signed body. The digest of the receipt, machine, launcher
  or image works as well. From then on, each comparison gives `authorization_withdrawn`:

```bash
uv run gefi-model ops withdraw authority host-record <digest> --state ~/gefi-model/state \
  --trust ~/gefi-model/trust --trust-head <head from your note> --actor <you> --reason <reason>
```

- An expired authorization is refused also for a run that was fine at its time. Keep the output of the first comparison.
- After a restart of the host, the boot is another one. Sign a new authorization.

Run `uv run pytest -q -s tests/isolation/test_observation.py::test_a_thousand_records_give_the_same_answers_again` for
the 1,000-record synthetic comparison. On the shared Linux host, the median fell from 21.63 ms on
`ba8182486fbc04d1fcf0ba896c5049e3fc1bb476` to 11.41 ms. The p99 fell from 140.05 ms to 61.67 ms. The recorder now
checks the time floor and the nonce in one verified walk under its transaction lock. Both revisions reproduced the
same expected verdict counts.

## Rehearse the specialist assurance boundaries

Run the local tests on invented inputs. The runner's test double checks evidence binding even when the machine cannot
start a shared-kernel guest. The observation suite checks signed synthetic documents. The research and backup tests
exercise withdrawn inputs, interrupted work, stale state and cleanup across restarts.

```bash
uv run pytest tests/isolation/test_runner.py tests/isolation/test_independence.py \
  tests/isolation/test_observation.py tests/isolation/test_authority_time.py \
  tests/isolation/test_authority_drill.py tests/isolation/test_run_ownership.py \
  tests/isolation/test_broker.py tests/isolation/test_research_isolation.py tests/isolation/test_ops.py
uv run gefi-model ops authority-drill
PYTHONPATH=tests uv run python -m isolation.benchmark_supervised_ops
PYTHONPATH=tests uv run python -m isolation.benchmark_research
```

A supervisor wired to a repository or revision outside the redeemed grant returns `revision_mismatch` before guest
execution. On a matching revision, a green pytest result and matching setup can still leave the controller handoff
`undetermined` with `outcome_not_independently_verified`. The raw receipt describes selection and setup, while a human
review still needs a trusted outcome. Preserve the exact `grant_digest`, `base_sha`, `inputs_digest` and runner receipt.
Vitest requires a separately reviewed backend. For restored state, compare the authority head and time against the
independent operator record before using any retained artifacts.

The simulated supervisor drill ran 25 pairs on shared Linux. Median restart cleanup was 21.6 ms, maximum cleanup was
52.7 ms, and 417,792 bytes of journals remained with zero simulated machines or scratch directories left. The synthetic
research drill measured median authorization at 0.81, 5.47 and 50.90 ms for 1, 10 and 100 parent grants. The three
withdrawal checks withheld the result 6.18–12.83 ms after revocation. These are mock workload measurements.

## Verify federated study readiness

Use the offline study authority, terms, round record and protocol exchange described in the study contracts. A repeated
round uses the original history for reproducibility and checks the latest consent versions and withdrawals before
returning a current result. The book checks the same head under its write lock. If another operator changed it during
review, reload the book and its current authority record. Do not retry with the previous consent snapshot.

Use `uv run pytest tests/isolation/test_assurance.py` to reproduce the synthetic withdrawal and parallel-review cases.
A matching synthetic exchange supplies contract evidence. An approved real backend, real participant authorizations,
and independent protocol review are still required for real-study assurance.

For `gefi.model.federated-assurance-decision.v1` or `gefi.model.federated-decision.v1`, keep the book's latest
head in the operator record. Supply it with `study-review --book ... --book-head ...`. An older backup that lacks
the recorded head gives `head_missing`. A supported round that expires before the book commits gives
`decision_expired`, and the book retains that observation after restart. `--reproduce` with a book refuses with
`decision_superseded` if another review changes its head before the result returns. Reload the book and check the
current consent and withdrawal records before retrying. A legacy round with a missing lookup entry returns
`chain_broken` without appending a duplicate. The ledger format is unchanged. Reproduction binds the
review-rule digest, so preserve the exact version for historical comparisons.

```bash
uv run pytest tests/isolation/test_study_time.py tests/isolation/test_assurance.py tests/isolation/test_federation_rounds.py
GEFI_MODEL_PRODUCT_REPO=/path/to/read-only/gefi uv run pytest tests/isolation/test_protocols.py -m requires_gefi
```

The product compatibility checks read the existing pin, `a81d26931d59006789e1157a0260df00c39da205`. Its coordinator
describes a [public synthetic simulation](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/services/fl-coordinator/coordinator.py#L1-L24),
and the verifier [reports unavailable qualification](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/services/zk-verifier/README.md#L3-L15).
Every synthetic study decision keeps `release: withheld`.

The `assurance()` measurement in `tests/isolation/timing.py` checks synthetic cohorts at four sizes. On the shared
Linux host, recomputing after a withdrawal took a median 5.2 ms for 10 participants, 335 ms for 1,000 and 3.97 s
for 10,000. These runs measure the decision code's overhead and leave protocol qualification to independent review.

## Run an offline financial study

[`StudyAuthority`](../src/gefi_model/policy/research.py) checks dataset rights.
[`StudyRunner`](../src/gefi_model/runner/research.py) prepares bounded private inputs and uses the existing offline
runner backend and journal. The authenticated host supplies the caller, a fixed command and image, a study plan, a
current dataset-rights resolver and a bounded data reader. The environment digest binds the action, image, command
arguments and backend. Keep the study state outside the checkout. The command can read its assigned inputs and can
publish one `result.json` artifact. Guest logs stay out of receipts and exports.

1. Choose one tenant, task, session, purpose and environment. Resolve the exact dataset generations and their content
   digests, row counts and input or target roles. For a #258 market view, use its re-openable receipt, check current
   rights, and calculate the exact staged bytes inside the trusted data adapter. [Point-in-time market tapes](https://github.com/GenerativeFinance/model/pull/283)
2. Have the issuer sign and register one ordinary broker grant per parent with the corresponding
   `gefi.model.financial-study-scope.v1` digest as its `task_digest`. Use the reserved
   `policy/.financial-research-authority` carrier with the `repo_read` capability and empty write and command scopes.
   The ordinary repository broker rejects the carrier. Its lifetime, revocation and epoch follow the existing ledger.
3. Allow exactly the necessary rights from `inspect`, `derive`, `fit`, `evaluate`, `export` and `retain`.
   Every parent must permit every requested use at the signed scope and in the current dataset-rights resolver. Fit and
   derivation require input-role data. Exact content shared between an input and a target is rejected, even under
   distinct dataset names. Broader alias and derived-target independence still use their separate admission checks.
4. Instantiate the authority with the latest head and time floor from the independent operator record. A restored
   authority must contain that head and have reached that time before any study can run. Record a fresh checkpoint
   after a restore and epoch advance, then issue new grants. Take away a dataset's rights in the trusted data source
   and revoke its parent grants. The read adapter must serve only the exact authorized generation.
5. Call `run(caller, plan, attempt)`. A durable copy requires `retain` on all parents. To release saved bytes, use
   `reuse` for the same scope or `export` with the additional export right. Neither operation selects a destination
   or sends data to a service. The caller handles the separately authorized destination.

### Withdrawal and recovery

The guest runs outside the ledger's writer transaction. The stop check reads every grant in one snapshot using the
durable authority clock. On withdrawal, expiry, halt, clock rollback or lost authority, the runner withholds results.
The runner removes staged inputs before opening the final publication decision. The decision checks all parents again
and rechecks current rights and expiry after any retained output has been written. The journal commits a success
receipt only if cancellation has not already committed for that attempt. On refusal or cancellation, it removes any
new artifact and records a withheld receipt. Publication uses a ledger decision followed by a journal commit. Cache
reuse and export require their own current-rights decisions. Previously retained bytes remain private and inaccessible
through the runner after withdrawal. Apply the source's retention policy to any separately held files or backups.

After an interruption, stop any old supervisor and reopen the same private state. Recovery reaps runs owned by a gone
process, removes staged inputs and unpublished artifacts, and closes their receipts as `run_interrupted`. Replaying an
interrupted attempt returns that receipt. To continue from a previously retained step, pass its
`request_sha256` as `checkpoint` with a new attempt under the same plan. The restart point is a completed step. The cache always gets checked against current authority. The ordinary backup and
restore tests for #132 also exercise exclusive publication, interrupted writes, and previous grants after a restore.

Record denied actions without input rows, output, or guest logs. A minimal mock receipt is shaped like this
(shortened IDs for display).

```json
{
  "format": "gefi.model.financial-study-receipt.v1",
  "run_id": "<opaque run ID>",
  "request_sha256": "<request digest>",
  "integration": "mock",
  "state": "withheld",
  "reason": "grant_revoked"
}
```

Other important outcomes include `research_scope_mismatch` for the wrong scope or generation binding,
`research_use_denied` for a missing or withdrawn right, `research_target_use_denied` for target misuse, and
`research_input_limit` for the tightest parent input budget. The authorized command's wall time, CPU, memory, process,
storage and output limits are sent to the offline backend. Synthetic answers show the policy and recovery paths.
Live study qualification still requires an independently approved host, approved commands and image, and a production
dataset-rights adapter. Revert the application to roll back this interface. The authority database schema is unchanged.
Quarantine the study scratch and artifacts and retain opaque audit and journal records as required by policy. Restore
authority only through the existing independent checkpoint and epoch procedure.

### Review the test and publication boundaries

Run the mock study and broker controls before testing a separately approved host.

```bash
uv run pytest tests/isolation/test_research_isolation.py tests/isolation/test_broker.py
PYTHONPATH=tests uv run python -m isolation.benchmark_research
```

The recovery drill stops the host fixture after it writes a retained output and before it records a terminal receipt.
Reopen a saved copy of the runner state with the current independent authority checkpoint. The interrupted artifact
must be removed. With a parent grant revoked, both the previous retained checkpoint and the new attempt must be denied
before any dataset is read. A separate authorized tenant can still finish using the same attempt label. On the primary
copy, use the same restart procedure before resuming healthy work. If the old owner is still live or cleanup fails,
stop and inspect the private directory rather than reconciling it by hand.

The review of [PR #311 at `8b8c7d9de8ee709ee0ab0bd82552f1d4a178c7f3`](https://github.com/GenerativeFinance/model/pull/311/commits/8b8c7d9de8ee709ee0ab0bd82552f1d4a178c7f3)
checked that the proposed source binding refuses a different repository or revision. Its raw setup diagnostic covers
selection and setup. Its controller statement leaves a positive setup verdict `undetermined`. The broker tests also
require a separate reviewer and bind an approval to an exact candidate, command and test selection. A recorded guest
result still needs outcome evidence from a trusted process. Vitest has no pinned independent harness.

The test supervisor destroys the scratch directory before sealing an exited result. It holds the authority ledger
writer lock while the run journal checks cancellation and the task's fencing token. It observes the clock again
before the journal commits. A withdrawal, halt, expired grant or request, backwards clock, cancellation or newer
lease can withhold the pending result. The terminal refusal leaves the guest report and artifacts out. If a
cancellation or revocation arrives after the commit, the original receipt stays in the journal for audit.

The executor checks live authority and the current lease before delivering any stored guest result. Its replay
uses the receipt's timestamps and execution boundary. An independence statement must match the complete recorded
result, including both timestamps. Keep the original result identity and the independent journal checkpoint outside
the candidate's worktree. A stale refusal is sufficient to stop processing, and an operator should use the
checkpointed journal when deciding what already ran.

For review, run the synthetic lifecycle tests and result load benchmark in a privately owned temporary directory
outside any Git worktree. The benchmark reports cold supervisor runs and executor replays separately and checks
that duplicate delivery leaves the guest invocation count unchanged.

```bash
uv run pytest tests/isolation/test_runner.py tests/isolation/test_research_isolation.py tests/isolation/test_broker.py
PYTHONPATH=tests uv run python -m isolation.result_load --history 10000 --cold 30 --repeats 1000
```

The simulator exercises state, budgeting, withdrawal and receipt handling with fixture code in the host process.
Real work requires independently approved hardware and boot and image identities, independent host observations of
effective network, resource, storage and cleanup boundaries, and a trusted outcome judge outside the candidate's
process.

For #44 review, check consent revision, expiry, withdrawal, conflicting and incomplete evidence, interrupted
publication and restart with the fixture-only assurance and federated-round suites. Product contract citations and
shape fixtures are pinned to `a81d26931d59006789e1157a0260df00c39da205`. The product reference
assurance document at `f12a5ee394c9de6ccee896e7d6b2ba2d35013789` also describes its execution as simulated.
Live federation remains withheld pending independently verified participant identities and consent, approval of the
specific backend and release, and independent verification of the deployed assurance controls.
[Pinned product reference](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/packages/federation/REFERENCE-ASSURANCE.md#L1-L8)
· [Product main snapshot](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/infrastructure/cloudflare/packages/federation/REFERENCE-ASSURANCE.md#L1-L8)

```bash
uv run pytest tests/isolation/test_assurance.py tests/isolation/test_federated_independent.py \
  tests/isolation/test_federation_rounds.py tests/isolation/test_study_time.py
```

### Synthetic authorization measurements

```bash
PYTHONPATH=tests uv run python -m isolation.benchmark_research
```

| Parents | Authorization median / p95 | Active poll p95 | Revocation to withheld result | Restart and cleanup | Resume from checkpoint |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 3.115 / 5.228 ms | 1.817 ms | 11.834 ms | 8.203 ms | 16.037 ms |
| 10 | 7.726 / 12.529 ms | 4.279 ms | 10.214 ms | 17.100 ms | 61.796 ms |
| 100 | 27.287 / 33.657 ms | 14.339 ms | 15.259 ms | 16.681 ms | 110.859 ms |

Measured on Cloud Linux x86_64 with file-backed SQLite. Authorization and active polls use 30 samples per size.
Empty audited decisions without parent checks had median times of 2.826, 3.565 and 2.589 ms respectively. The mock guest
sleeps for 10 ms between stop checks. Cancellation, restart and resume use one sample per size. The 100-parent
checkpoint resume fell from 1,567.275 ms when staging rechecked every parent for every file to 110.859 ms with bounded
interval checks during staging and a forced check before launch. The timing runs shared the host with tests. These are
synthetic measurements and establish no production cancellation SLA.

The publication drill on Cloud Linux x86_64 used file-backed SQLite on tmpfs. The last-parent revocation committed
after input cleanup. Time from that commit to a withheld result was 1.323 ms for 1 parent, 5.602 ms for 10 parents,
and 9.153 ms for 100 parents, with one trial at each size. Median audited authorization across 30 trials per size
was 0.955, 3.980 and 28.379 ms respectively. Restart and orphan cleanup took 12.733, 15.523 and 15.970 ms in the
same run. These figures measure the mock host path.

The GeFi dated-input contract separates input and target views and rechecks rights on each read. This study gate
reuses that boundary through the host data adapter. [Read-only product reference](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/docs/financial/dated-input-view.md#L1-L35)
