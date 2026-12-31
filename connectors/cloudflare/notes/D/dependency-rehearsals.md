# Dependency and recovery rehearsals

Refs #71, #72, #73, #74 and #124. The operating base is model main at
`59b3665228520b40cd794d520a2095be311fb071`. [PR #290](https://github.com/GenerativeFinance/model/pull/290) covers restored inventory and explicit rollback schema evidence. This rehearsal covers dependency ordering inside a change plan and the readbacks that let the next step proceed.

## Planning and rollback

The compiler resolves existing named Worker bindings inside the approved project and environment and infers edges to other changes in the plan. It also honors explicit edges and exact references in the desired state. The same set of compatible changes produces the same digest and order. The plan binds the identity, state digest and revision of each resolved binding. At dispatch, a dependency changed by this job must still match its final readback. The comparison also runs before another traffic step in the same Worker release.

The fixture combines a D1 replication update, a Queue delivery setting, a deploy of the Worker that uses them, and a deploy of a Worker that calls that first Worker. A failed D1 update stops the dependent deploy. A Queue rename that would invalidate an existing binding is refused. Retention shortening needs a data recovery plan and independent human approval at the higher capability. The connector rehearsal keeps existing Worker binding definitions and updates settings on their associated resources. Changing a Worker’s binding definitions through the upload path remains unsupported.

A recovery proposal carries reverse dependencies so recompiling it preserves the safe order. An unresolved dependent holds its prerequisites. A changed or unverified target requires a new observation before proposing a reversal. `reviewRecovery` compiles the candidate and runs the existing release, storage and edge preflights. The rollback target must be known good, present and compatible with the observed bindings, lifecycle, secrets, and declared D1 histories. The separate PR #290 is required to refuse a rollback whose bound D1 database has no schema declaration. Its version metadata is bound in the new plan. All recovery still requires exact, independent human approval. A code rollback makes no claim about restored data.

GeFi product verification used the manifest builder at `a81d26931d59006789e1157a0260df00c39da205`. It binds the source SHA, run and attempt, ordered components, bundle and configuration hashes, and the migration digests. The rehearsal uses fixture bytes and the simulated gateway. [Pinned GeFi manifest builder](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/cloudflare_release.py#L102-L126)

## Repeat the offline drills

Run in `connectors/cloudflare` with Node 22.24.0 and the lockfile dependencies.

```bash
npm ci --ignore-scripts
node --test 'tests/D/*.test.ts'
node tests/D/dependency-rehearsal.ts
npm run check
```

Copy the same `tests/D/dependency-rehearsal.ts` driver into a detached baseline worktree at the SHA above to repeat the comparison. The interpretation sweep omits explicit edges for the named bindings and evaluates all 24 permutations of the four requests. The execution sweep supplies the same explicit order in both revisions so the baseline reaches the same boundaries.

| Measure | Baseline | Updated |
| --- | ---: | ---: |
| Correct canonical plan and order | 0 / 24 | 24 / 24 |
| Persistence boundaries covered before and after each write | 29 | 29 |
| Execution boundaries covered before and after each refresh, send or health response | 24 | 24 |
| Verified after interruption | 92 / 106 | 92 / 106 |
| Held for an unobserved outcome | 14 / 106 | 14 / 106 |
| Duplicate sends / effects | 0 / 0 | 0 / 0 |
| Distinct simulated effects | 686 | 686 |
| Recovery p50 / p95 | 7.42 / 20.95 ms | 7.20 / 23.84 ms |

Latency measures the resumed call. The table shows medians of the per-run percentiles across three alternating runs with the other local suites idle. Candidate p95 ranged from 17.28 to 25.84 ms. While checks were running concurrently, median p95 was 200.62 ms on the baseline and 259.59 ms on the candidate. The held cases kept their environment reservation and repeated terminal reads produced no additional commands. Separate fixtures cover reordering, changed dependencies after readback, altered rollback evidence, rejected D1 settings, and incompatible Queue changes.

## Production blockers

The suite injects faults at the journal’s store interface and simulated provider boundary. Real process crashes, filesystem durability, backup restoration on another host, provider-side timeout ambiguity and propagation still need lab evidence. The gateway can refresh the target of an individual call. It consumes the host’s last scoped inventory for other resources. A production trial needs a trustworthy, current dependency snapshot, protected restore witnesses, real credential and permission validation, and an independent reviewer. The phase gates still require the approved isolated development deployment and recovery counts before any production decision. [Phase gates](https://github.com/GenerativeFinance/model/issues/48)
