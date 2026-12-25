# A rollback does not fit the data

**When:** `cf_validate` or the rollback names `schema_incompatible`, `binding_missing`, `lifecycle_incompatible` or `data_recovery_plan_missing`.

**Who:** data owner, service owner

## Steps

1. **Decline the rollback.** Old code on new data can destroy it. Pressure of time is no reason.
2. Stop new writes if they make it worse. That is a change of its own and needs its own approval.
3. Write down the present schema position, the wanted version and what does not fit.
4. The data owner chooses one: repair forward, make the old code fit, or restore data. A restore loses what was written since the backup, so the owner states how much.
5. Test a restore of exactly this state in an isolated place first.
6. Plan the chosen way as a new change, with its own approval.

**Expected:** The rollback is refused before any command. The present version keeps running.

**Stop and escalate when:** Someone asks to skip the check.

**Escalate to:** data owner, then the project owner.

Rehearsed by `data-incompatibility` in [drill.ts](drill.ts), on synthetic data only.
