# Deployment and disaster recovery rehearsal

Refs #71, #72, #73, #74 and #124. The operating base is model main at
`c4a217ed5103f66dc2de88c4fdc9a09e3f38c788`. All results are `integration: mock`. [Previous restore and rollback coverage](https://github.com/GenerativeFinance/model/pull/290)

The release manifest contract was checked read-only at GeFi commit `a81d26931d59006789e1157a0260df00c39da205`.
It binds source SHA, CI run and attempt, environment, ordered components, exact bundle and configuration hashes, and
D1 migration digests. The rehearsal uses fixture bytes and the simulated gateway. [Pinned product manifest builder](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/cloudflare_release.py#L102-L127)

## Boundaries exercised

- The provisioning fixture adds a D1 database, private R2 bucket, Queue and KV namespace. It also updates an existing D1
  setting and Queue configuration, then deploys two Workers in dependency order. The first Worker waits for the approved
  resource changes and the second waits for the first. Each attempted command is checked against the exact approved
  step, resource and settings. The existing suite also covers incompatible D1 rollback, stale preflight, conflicting
  changes, queue retention, and redacted configuration operations.
- The driver interrupts each recorded journal write and each provider refresh, send and health call before and after the
  boundary. It resumes against the same provider with a new journal handle. A lost send acknowledgement is resolved by
  readback when the effect is known. Missing proof keeps the environment reserved. Repeating a terminal call leaves the
  receipt head unchanged.
- A restore opening now commits its exact journal prefixes and owner line in the same witness record as the opening.
  A restart can authorize ordinary journal extensions between that point and the next host note. If another older copy
  replaces the store first, the witness closes a new generation and reconciliation compares against the opened state.
  The two publication cuts exercise a FileStore witness with a simulated exception before or after its `putOnce`.
- A delayed health response must agree with the host's current serving state and the recorded revision. A different
  state after the original readback ends in `readback_differs` and leaves the environment reserved. When the current
  observation is unavailable, the job waits for readback. A restore beginning during the health call keeps the job
  unverified and the owner line in place.

## Operator checklist

1. Stop release processes before replacing a journal. Preserve the independent witness outside the restored backup.
   Record the scope, store identity, latest known owner line, journal head, and outstanding provider requests.
2. Run the existing authority recovery procedure and advance its epoch. Reconcile one published inventory revision with
   current resource state, version origins, and known D1 migration prefixes. Preserve the authorization and journal
   evidence for each scoped request.
3. Keep the environment held when any dispatch is unresolved. Use provider readback or independently reviewed evidence
   to determine its effect. Resuming the same request must reuse its existing receipt history. A later plan needs its own
   exact approval and current preconditions.
4. Open only after the comparison accepts or an independent reviewer signs the exact held result. An interrupted opening
   can be retried. Once its record is present, restarting must retain the matching journal prefixes and owner line. A
   legacy opening without a checkpoint can match only its exact recorded journal until the host writes a new note.
5. Refresh the host's scoped Worker inventory before passing health to the release book. Compare the deployment revision,
   active versions and traffic shares to the recorded readback. Separate a missing observation from changed serving state.
6. Before rollback, recheck release identity, all bindings, known-good version evidence, lifecycle configuration and each
   D1 migration prefix against the current data state. Plan data restoration separately. [Restore and rollback procedure](restore.md)

These drills model lost acknowledgements and persistence cuts at instrumented interfaces. The witness test uses a local
FileStore, with a synthetic store and provider. Actual power loss, remote durability, provider propagation and a real
data restore remain unverified. Production qualification and independent human review are pending.

## Reproduce

Run from `connectors/cloudflare` with Node 22.24.0.

```bash
npm ci --ignore-scripts
node --test 'tests/D/*.test.ts'
node tests/D/matrix.ts
node tests/D/dependency-rehearsal.ts
node tests/D/dependency-rehearsal.ts --create-resources
```

For the baseline comparison, copy only the current `tests/D/dependency-rehearsal.ts` driver into a detached checkout of
the base commit and use the same commands and fixtures.

## Recovery measurements

| Measure | Ordered deployment (candidate) | Deployment with provisioning (base → candidate) |
| --- | ---: | ---: |
| Persistence boundaries exercised on both sides | 29 | 45 → 45 |
| Provider boundaries exercised on both sides | 24 | 36 → 36 |
| Interruption cases | 106 | 162 → 162 |
| Verified | 92 | 140 → 140 |
| Held with the environment still reserved | 14 | 22 → 22 |
| Distinct simulated effects | 686 | 1,650 → 1,650 |
| Duplicate sends / duplicate effects | 0 / 0 | 0 / 0 → 0 / 0 |
| Recovery call p50 | 7.92 ms | 23.30 → 21.27 ms |
| Recovery call p95 | 27.90 ms | 66.19 → 75.21 ms |

The provisioning fixture records 79 verified and 11 held cases at persistence boundaries and 61 verified and 11 held
cases at provider boundaries. The provisioning timings are medians of the per-run percentiles over three alternating
runs on a shared Linux host. The ordered-deployment timings are from one candidate run. Percentiles measure the resumed
call and do not estimate a production recovery time.

Four controls fail at the operating base and pass on the candidate. They cover a second stale restore, a delayed health
response against changed state, interruption around witness publication, and a restore during the final health observation.
The legacy opening control passes on both revisions.
