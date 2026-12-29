# Development release and backup rehearsal

Refs #71, #72, #73, #74 and #124. The operating base is model main at
`ba8182486fbc04d1fcf0ba896c5049e3fc1bb476`. The rehearsal uses the mock Cloudflare gateway and synthetic builds, health
responses, D1 histories and approvals. Use the actual provider qualification process for any later request to run on a
development account.

## Build and plan

1. Choose one release owner and an independent reviewer. Record the project, account, environment, operation scope,
   budget, pinned runtime version, and start and expiry times. An isolated development trial needs its own authorization
   covering the specific account and operations.
2. Start from the reviewed full commit SHA and build attempt. Check the source SHA, run ID and attempt, selected environment,
   ordered Workers, bundle bytes, configurations and migration digests against the manifest. Use an offline fixture or
   a separately authorized build-only runner. The stored-build test reads synthetic bytes directly. The release identity
   used for readback includes both the source SHA and the manifest digest.
3. Compare sanitized Terraform or Pulumi intent with the scoped inventory. An update needs both its before- and after-state.
   Unknown writable fields, target or type changes, replacement paths and absent ownership are blockers. The compiler
   binds the live before-state, dependencies, scope, cost, expiry and artifact. Verify every blocker from `cf_validate`
   before approving. Stale or unusable evidence requires a new observation.
4. Check bindings against the same project and environment and confirm the D1 prefix for every required schema. Choose a
   rollback target with verified origin, known bindings, matching lifecycle and secret generations, and compatible
   migrations. A prior split cannot be automatically restored by the single-version rollback contract. Rehearse any data
   restore separately with an approved backup and an independent comparison.
5. The reviewer signs each exact plan part. The engine journal identifies the job that owns the environment. The policy
   release digest also commits to the source and manifest. Recovery translates the engine job to its policy release when
   it asks for ownership. Keep both identities with the change evidence.

GeFi's manifest builder at the repository pin records source, run and attempt plus bundle and configuration hashes. The
read-only comparison at GeFi main `19e75096647c9f3171da8a4b32ad6d45bc429192` confirmed those fields are still present. The
development rehearsal uses the model's offline fixture and the mock gateway.
[GeFi pinned manifest builder](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/cloudflare_release.py#L102)
· [GeFi current manifest builder](https://github.com/GenerativeFinance/gefi/blob/19e75096647c9f3171da8a4b32ad6d45bc429192/platform/ci/cloudflare_release.py#L103)

## Interrupt, verify and recover

Run from `connectors/cloudflare` with the pinned Node runtime and private temporary state.

```bash
node --test 'tests/D/*.test.ts'
node tests/D/matrix.ts
node tests/D/bench-restore.ts 100 1000
```

Record the intended serving version before each traffic step, the version and traffic returned by readback, and the health
response identity. Separate the upload receipt from the deployment receipt. If either acknowledgement is lost, settle the
recorded intent with a bounded readback. A command with an unresolved outcome remains held. A fresh approval for an old
plan cannot replay its effects.

For a backup drill, stop the release host, preserve the independent witness, restore a synthetic journal and advance the
authority epoch. Compare current approvals, journal owner and receipt heads, inventory revision, observed deployments,
build origins and applied migration prefixes. A signed decision about held findings covers the exact evidence and
generation. A changed snapshot or approval checkpoint requires a new review. A denial requires better evidence. Verify
that a second opening of the same generation leaves the same terminal result. Close out the drill with the exact identity,
calls, effects, and residual holds.

## Reconciliation benchmark

The synthetic journal benchmark creates two receipts per job and runs seven comparisons per size in a fresh Node 22.24.0 process. It counts journal store reads and checks a repeatable, accepted result. Both variants ran on a shared cloud runner with other tests in progress.

| Jobs | Journal reads, main → branch | Median, main → branch | p95, main → branch |
| ---: | ---: | ---: | ---: |
| 100 | 1,200 → 400 | 152 → 80 ms | 417 → 284 ms |
| 1,000 | 12,000 → 4,000 | 5,443 → 1,696 ms | 9,567 → 2,622 ms |

The benchmark uses an in-memory journal and witness. The timing includes validation and evidence hashing and gives no estimate of production storage latency.

## Compatibility and handoff

| Stored state | Rehearsal behavior |
| --- | --- |
| New deployment plan and release identity record | Verify the source and manifest commitment on load and on readback. |
| Older deployment plan without a source-bound release record | The active plan is refused. Preserve the journal and reconcile any uncertain effects before issuing a new approval for a newly compiled plan. |
| Existing settings or rollback plan whose policy and engine release digests are identical | The identity remains the engine plan digest. |
| Existing witness notes and already completed openings | Read the existing format and verify the recorded reconciliation digest. New openings also seal the opening timestamp and reviewer. |
| Missing witness, unread migration history, unknown build origin or unresolved dispatch | The host needs independent evidence. Follow the denied or held outcome and keep the affected release owner until the recovery procedure resolves it. |

The witness must stay outside the release backup. The host supplies the authority checkpoint and current evidence from
its trusted ports. Receipt comparison alone cannot establish what happened while both the release journal and witness
were unavailable. Worker rollback moves traffic and does not restore data. Keep mock evidence, CI and a separately
authorized real trial distinct.
[Full restoration checklist](restore.md) · [Merged PR #109 CI at `9397d82837bb9d15bf455a1cd5abb0b4331812c6`](https://github.com/GenerativeFinance/model/actions/runs/52105927182)
