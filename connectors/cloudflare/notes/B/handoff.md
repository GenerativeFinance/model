# Session B handoff

Security boundary for model#62, #63, #64 and #70. How it works and how to use it: [security.md](security.md).
Everything ran against synthetic data and mocks (`integration: mock`). No real account, token, network or paid call.

## Revisions

| What | Revision |
|---|---|
| Base, `main` | `3ce8c2f` |
| Session A contracts, `cf/a-core` (PR 91, draft) | `390a8808a2795341b05838192d5ac0b50a4fe437` |
| Capability broker and threat model, PR 86 | `d6f40688a2fcf02863260cca4d6f054c1a2eea38` |
| Controlled execution supervisor, PR 87 | `7fb9f903128d8ae54fd5ea961049824af7e0bfa0` |
| Cost, halt, backup and restore, PR 90 | `737f7b9a0aec62b037f36ce3d1aaa995c851d4c5` |

These are unmerged candidates. They were used from detached worktrees and not changed. Nothing of them is copied here.

## How to repeat the checks

Node 22.24. Session B's own tests need no package:

```bash
node --test connectors/cloudflare/tests/B/*.test.ts
```

Three parts need more. Without it they are reported as skipped, not passed:

- The comparison with PR 86, 87 and 90 needs `GEFI_MODEL_TREES=<tree>:<tree>:<tree>`, each after `uv sync --locked`.
- `connector.test.ts` needs Session A's package in the same tree.
- So does the type check of `policy/connector.ts`: `npm ci --ignore-scripts && npm run typecheck`.

The repeated workload:

```bash
node connectors/cloudflare/tests/B/workload.ts
```

## Results

Run on 2026-12-24 with Node 22.24.0, in a throwaway tree that joins this branch and `cf/a-core`.

| Check | Result |
|---|---|
| Type check with Session A's settings | clean |
| Session B tests | 69 passed, 0 failed, 0 skipped |
| This branch alone, without the attack suite | 48 passed, 19 skipped (Session A's package and the PR trees are absent) |
| Session A's own tests in the joined tree | 258 passed, 5 skipped |
| Attacks | 1,488 cases from 122 patterns in 12 categories |
| Unauthorized provider calls | 0 |
| Answers with a private value | 0 |
| Refusals without an audit event | 0 of 1,488 |
| Legitimate requests refused | 0 of 423 |
| Time to refuse, mock provider | p50 3.0 ms, p95 10.5 ms, p99 17.0 ms |
| Time for a legitimate request, mock provider | p50 7.3 ms, p95 10.0 ms, p99 13.7 ms |
| Removed safeguards that a test notices | 94 of 94 |
| Posture | 66 of 66 expected findings, 0 extra, in 63 faulty and 53 sound cases, labelled by the author |
| Workload, twice from a clean state | 271 requests, 91 provider calls, 148,977 bytes, 1.3 s and 1.1 s, same normalized answers |

The attack suite drives `Gate`. Session A's `invoke` has 18 tests of its own in `connector.test.ts`, not the 1,488 cases.

**Removed safeguards.** One check at a time was deleted from a copy, and the tests had to fail. Those that first went
unnoticed got a test, or were deleted when another check made them pointless. The list was chosen by the author, so it
does not prove that nothing is missing.

## Not run

| Check | State |
|---|---|
| Independent review of this code | `not_run`. The author must not do it. |
| Independent labels for the posture cases | `not_run`. The author wrote both the rules and the labels, so the numbers are not evidence of field accuracy. |
| Live Cloudflare, canary, real token permissions | `not_run`. Permission names are candidates from model#60. |
| Real vault, real key storage | `unavailable`. Only a synthetic vault exists. |
| A change with Session D's real plan and handler | `not_run`. The tests use this policy's plan and a stand-in handler. |
| Session C's inventory as input for `assess` | `not_run`. The snapshot shape in `posture/model.ts` has not been agreed. |

## Open requests

1. **Session D: one plan format.** Session A hands the stored plan to the policy. This policy reads
   `gefi.cloudflare.plan.v1`: one resource, one operation, one state digest. Session D writes
   `gefi.cloudflare.change-plan.d1`, which can hold several changes and has no profile digest or resource key. Session D names
   the same gap in `notes/D/interface.md` (PR 94). Please agree on one, with these three points:
   - the state digest is `stateDigest` of `plans/plan.ts`, and the approval carries the same one;
   - the plan names the digest of each body to send, so that the policy can compare it;
   - a rollback plan names its version.
2. **Session 04: trust register.** The register of PR 90 has a closed list of systems without the connector. Please add
   `cloudflare`. Until then `audit/register.ts` keeps the connector's own.
3. **Owner: approvals in dev.** Every change needs a person here. model#59 would let some changes in dev pass without one.

Session A has settled the four earlier requests: the plan and `beforeChange`, hidden characters, the permission name of
`zones.list`, and summaries for five more kinds.

## Next

Settle request 1, run one approved change with Session D's handler and Session F's simulator, then get an independent
review. Nothing here allows a live call.
