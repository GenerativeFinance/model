# The audit ledger is lost or damaged

**When:** `audit_failed`, a broken chain, a missing file. Work has already stopped by itself: without a record nothing runs.

**Who:** operator, and an auditor who holds the digests

## Steps

1. Keep the damaged file. Do not open it for writing and do not delete it.
2. Get the backup, its manifest digest, the register of withdrawals and its head. The digest and the head must come from **outside** the backup.
3. Restore to a path that does not exist, with `restore` in `audit/recovery.ts`.
4. Check every chain with `journal.verify`.
5. Compare the time after the backup with the provider's audit log. The restored ledger does not know it.
6. The operator releases the halt, and profiles are activated again.

**Expected:** The restore ends halted, with every withdrawal applied again. Used approvals stay used.

**Stop and escalate when:** `register_required` or `backup_invalid`. Do not work around either one.

**Escalate to:** auditor, then the security owner.

Rehearsed by `recover-audit-evidence` in [drill.ts](drill.ts), on synthetic data only.
