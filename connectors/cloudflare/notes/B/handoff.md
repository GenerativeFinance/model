# Session B handoff

Security boundary for model#62, #63, #64 and #70. How it works and how to use it: [security.md](security.md).
Everything ran against synthetic data and mocks (`integration: mock`). No real account, token, network or paid call.

## Revisions

| What | Revision |
|---|---|
| Base, `main` | `3ce8c2f` |
| Session A contracts, `cf/a-core` (PR 91, draft) | `fee030e243dfaabecc296bb9f528cd6b42842228` |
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
| Session B tests | 61 passed, 0 failed, 0 skipped |
| This branch alone, without the attack suite | 48 passed, 11 skipped (Session A's package and the PR trees are absent) |
| Session A's own tests in the joined tree | 244 passed, 5 skipped |
| Attacks | 1,488 cases from 122 patterns in 12 categories |
| Unauthorized provider calls | 0 |
| Answers with a private value | 0 |
| Refusals without an audit event | 0 of 1,488 |
| Legitimate requests refused | 0 of 423 |
| Time to refuse, mock provider | p50 2.4 ms, p95 6.8 ms, p99 11.6 ms |
| Time for a legitimate request, mock provider | p50 7.2 ms, p95 9.5 ms, p99 10.6 ms |
| Removed safeguards that a test notices | 81 of 81 |
| Posture | 66 of 66 expected findings, 0 extra, in 63 faulty and 53 sound cases, labelled by the author |
| Workload, twice from a clean state | 271 requests, 91 provider calls, 148,977 bytes, 1.6 s and 1.7 s, same normalized answers |

The attack suite drives `Gate`. Session A's `invoke` has 10 tests of its own in `connector.test.ts`, not the 1,488 cases.

**Removed safeguards.** One check at a time was deleted from a copy, and the tests had to fail. The first run left 24 of
82 unnoticed. 23 got a test. One could never act and was deleted. The list was chosen by the author, so it does not prove
that nothing is missing.

## Not run

| Check | State |
|---|---|
| Independent review of this code | `not_run`. The author must not do it. |
| Independent labels for the posture cases | `not_run`. The author wrote both the rules and the labels, so the numbers are not evidence of field accuracy. |
| Live Cloudflare, canary, real token permissions | `not_run`. Permission names are candidates from model#60. |
| Real vault, real key storage | `unavailable`. Only a synthetic vault exists. |
| Changes through Session A's connector | `unavailable`. Refused by design, see below. |
| Session C's inventory as input for `assess` | `not_run`. The snapshot shape in `posture/model.ts` has not been agreed. |

## Open requests

1. **Sessions A and D: changes.** The ports have no place for the plan or for reading the state right before sending. A
   `PolicyPort` method such as `beforeChange(context, decision, observedDigest)` would do. Until then changes stay refused.
2. **Session A: hidden characters.** Provider text with a direction or zero-width mark fails the output schema before
   the redactor runs. Nothing leaks, but whoever can name a resource can make its reads fail.
3. **Session A: one permission name.** `zones.list` needs `Zone Zone Read` in the register and `Zone Read` here. The
   policy refuses it until one name is confirmed.
4. **Session A: more reads.** This policy allows inspecting a Worker route, R2 bucket, KV namespace, Access application
   and Access policy, but no registered operation provides them with the same permission.
5. **Session 04: trust register.** The register of PR 90 has a closed list of systems without the connector. Please add
   `cloudflare`. Until then `audit/register.ts` keeps the connector's own.
6. **Owner: approvals in dev.** Every change needs a person here. model#59 would let some changes in dev pass without one.

## Next

Settle request 1, connect the change path, then get an independent review. Nothing here allows a live call.
