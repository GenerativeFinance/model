# After a backup of the release store was put back

Refs #124. The code is `release/restore.ts`. Everything here ran against a simulated provider.

**Why it matters.** A store that was put back is complete and consistent, and it is old. It does not know what was sent
after the backup. Without a check, the engine continues an old job and uploads a second time. The first test in
`tests/D/restore.test.ts` shows exactly that, and shows that the gate prevents it.

## How it works

The host keeps a second store, the **witness**, outside the backup. It holds a record after every call, one line for each
restore, and one line for each opening. From the first of these lines to the second, the environment is closed: no job
runs, no receipt is written and no other job gets the environment. Opening compares:

| Compared | Findings that need better evidence | Findings that a person can decide |
|---|---|---|
| The journal with the last record | `journal_damaged`, `journal_diverged` | `backup_stale`, `checkpoint_missing`, `owner_changed`, `unknown_send` |
| The approvals | `approval_checkpoint_missing`, `approval_ledger_behind`, `epoch_not_advanced` | `grant_changed` |
| Session C's evidence | `inventory_incomplete`, `inventory_revision_mixed`, `inventory_older_than_checkpoint`, `inventory_older_than_journal` | `state_unexplained`, `origin_missing`, `version_missing` |
| The migrations | `migration_history_unread` | `migration_behind`, `migration_incompatible` |

The witness is asked about the owner and about uncertain commands too. A job that the old store has never heard of is
still named when the witness knows that its command may arrive. An owner line that a receipt names and that is gone
counts as `journal_damaged`.

- **Accepted**: nothing was found. The environment opens. Jobs that were verified stay verified.
- **Held**: a person with class H signs a decision about exactly this result. It names the digest, the restore, the epoch
  and the findings, and lives for an hour at most. The person who put the store back cannot sign it. A change to the inventory revision, version origins, migration evidence or approval checkpoint voids the decision even when the list of findings stays the same.
- **Denied**: no decision helps. Get the missing evidence and compare again.

After the opening, a plan from before it sends nothing more, also with a new approval. What it had already sent is still
settled by reading. Opening does not put anything back and does not free an environment that a job still holds.

## Checklist for the host

1. Keep the witness on another disk or host than the store. It must never be part of the same backup.
2. After every call, write a record: `gate.note(situation, now)`. It is refused while the environment is closed.
3. Before a restore, stop all processes that use the store.
4. Restore Session B's ledger with its own procedure, or move its epoch with a halt and its release. Without a new epoch
   the environment does not open.
5. Put the store back, then call `gate.begin(name, now)`. If somebody forgets this, `ReleaseBook` notices at its start
   that the store lacks receipts or an owner line that the witness knows, and closes the environment itself. It cannot notice when the
   witness has no record.
6. Take a new scan with Session C. Give `sightOf` its `resourceEvidence` for each resource from the same published
   snapshot. A mixed revision gives `inventory_revision_mixed` and keeps the gate closed. Incremental scans may retain
   older per-resource observation times, so check the existing freshness findings too.
7. Call `gate.open(...)`. If it is held, a person looks at the provider before signing. For `unknown_send` and
   `origin_missing` that means the list of versions and deployments.
8. Write a new record. Then make new plans.

If two people restore at the same time, only the one who began last can open. A process that ends in the middle leaves the
environment closed. Calling `open` again is safe.

## What works with what

| Store from | Witness | Result |
|---|---|---|
| From before 27 December 2026 | Any | Refused as `journal_damaged` as soon as it has an owner line |
| This change | None | Works. A restore is not noticed |
| This change | New and empty | Works. A restore needs `begin`, and is held with `checkpoint_missing` |
| This change | With records | Restores are noticed and compared |
| This change, read by older code | Ignored | The older code reads the same receipts and has no gate. Do not go back to it while an environment is closed |

`Host.gate` and `Ports.fence` are optional. **Since 27 December 2026 the owner lines carry a digest.** A store from before
that is refused as `journal_damaged`, and older code ignores the digests. No such store exists outside tests, so there is
no conversion.

## Offline recipe: go back after a restore

This is a rehearsal. It sends nothing to a real account.

```bash
cd connectors/cloudflare
```

```bash
node tests/D/matrix.ts restore
```

1. Open the environment as above. The old plan is over, whatever its state was.
2. `proposeRecovery(plan, report, inventory)` says what can go back. After a held restore the restored receipts may be
   too short for this. Then describe the change by hand from the new scan.
3. Compile a new plan, get new approvals, and name the job that holds the environment in `recovers`.
4. A rollback is refused with `version_evidence_missing` or `rollback_version_missing` while a version on the way has no
   record. A record that was lost with the store comes back only through `reviewedEvidence`, a full comparison with a
   reviewed build.
5. Check every D1 binding on the rollback target against the target's recorded schema requirements and the current
   migration history. `database_undeclared` requires complete reviewed version evidence. `schema_incompatible` requires a
   compatible target or a separately authorized data recovery followed by a fresh scan and a newly reviewed plan.
6. Going back to an older Worker version restores no data.

## Results

The latest results are in the [development rehearsal report](development-rehearsal.md#follow-up-simulator-matrix). The table below records the original restore drill.

| Check | Result |
|---|---|
| Restore cases through the whole connector | 211 of 211 as expected: 25 accepted, 156 held, 30 denied |
| Effects after a restore | 1, the allowed control. No effect twice |
| Time for all comparisons of a case, 95th percentile | 12 to 14 ms, in memory |
| Safeguards of the gate and its four calls in the engine, each switched off once | 48 of 48 noticed by `tests/D/restore.test.ts` alone |

## Limits

- `not_run`: a restore of a real host, and of a real D1 database.
- A job counts for every environment that shares the store. An uncertain job in one of them holds the others as well.
- If a change was made and reverted by somebody else after the backup, the state looks as noted. Only the provider's own
  audit log shows it.
- When the store was copied right before an answer on health and the witness did not hear of that answer, the restore is
  accepted. The job is then less far than it was, and its plan is over.
- `inventory_older_than_journal` compares clocks. The host and the scan need the same time.

The [disaster recovery rehearsal](disaster-recovery.md) records the opening's durable checkpoint and the startup check
for a second restore before the next host note. It also covers refreshed serving evidence before health confirmation.
