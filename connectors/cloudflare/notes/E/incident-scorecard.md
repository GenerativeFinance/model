# Shadow incident corroboration scorecard

Refs #75, #76, #77, #78, #84 and #126. These drills use synthetic provider data, deployment histories,
queue and charge fixtures, and a local SQLite store. The comparison base is
`c4a217ed5103f66dc2de88c4fdc9a09e3f38c788`. The evaluator and labels were authored with the changes.

## Evidence and operator use

| Observation | What to verify before recommending a change |
| --- | --- |
| Release and request errors | Anchor correlation to the affected Worker's first observed service-error bucket. Earlier usage changes stay visible on their own timeline. A deployment after the whole failed bucket is too late to explain it. A deployment within that bucket leaves its order unresolved. Read error cohorts for the exact serving interval, and compare the release timestamp and version against the deployment impact and release receipt. |
| Other failures in the same interval | A control must have a definite rise or enough observations to put both error-share upper bounds within its service policy. A small nonzero count or a missing control leaves the comparison open. A confirmed concurrent rise prevents a release rollback from passing patrol review. |
| Delayed or partial logs | Check the complete-through interval and the gap list. Retry the same window with an approved read. Events after the observation boundary and skewed records are excluded from the correlation. |
| High wall duration | Read the optional CPU evidence for the same window after the primary signals. The case and draft show separate highest observed bucket p99 values, timestamps, sampling and coverage. These are descriptive statistics. CPU evidence alone confers no diagnosis or change permission. |
| Queue backlog | Confirm the scoped backlog and consumer health, then verify the consumer inventory and downstream capacity. Another monitored user of the same queue, missing probe or poor service health holds concurrency recommendations for review. |
| Usage and infrastructure cost | Usage anomalies indicate unusual scoped consumption. An allocated cost estimate also requires a rate and measured usage for all members of the approved allocation rule. The estimate and the fixture-price cost of investigation are separate measurements. |
| Restart | Reopen the private monitoring store, verify receipts, and inspect its last round before sending a new draft. Budget observations and denied reservations preserve existing approval, reservations and halt. An authorized update still goes through the existing atomic write. |

Before moving a proposal out of shadow mode, require current authorization, the affected resource and its exact evidence,
applicable scope, and independent review. The verified GitHub and deployment paths remain separate. The rehearsal supplies
no live writer, targets or billing source. Dataset entitlement, billed amounts, independent labels and live qualification
are `not_run`.

The read-only product reference is `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`. Liveness requires a
successful HTTP status and `ok: true`. Readiness requires consistent status, Boolean `ok`, role and named check states.
[Product liveness implementation](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/cloudflare_health.py#L32-L48) ·
[Product readiness implementation](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/cloudflare_readiness.py#L49-L64)

## Reproduction

Run from `connectors/cloudflare` with Node 22.24.0.

```sh
npm ci --ignore-scripts
npm run check
node tests/E/incident-scorecard.ts --check
node tests/E/shadow-replay.ts 1 2 5 6
```

To compare with the base commit, put the scorecard script in the corresponding path in a detached base worktree and run
without `--check`. Keep the script and seed set fixed. The `inputs` digest binds the generated world definitions and
expected outcome categories. The `results` digest covers the classification, case evidence and execution flag for each
world. Timing is excluded. The repeat-alert trials also publish a separate digest. `--check` requires the candidate
outcomes and checks that allocation, budget, restart and zero-effect controls pass.

## Synthetic results

Each row uses eight seeds and different request denominators from the simulator, with exact and sampled telemetry. The weak
control fixture replaces only one peer's counts with a complete series of one request per row and zero reported errors.

| Scenario | Base | Candidate |
| --- | ---: | ---: |
| Withhold release attribution when the deployment follows a whole failed bucket | 0/8 | 8/8 |
| Leave an underpowered control comparison open | 0/8 | 8/8 |
| Abstain on an interior gap in the release log cohort | 8/8 | 8/8 |
| Rank both concurrent faults on different Workers alongside a harmless deployment | 8/8 | 8/8 |
| Rank release by error onset and retain the earlier usage spike as an alternative | 0/8 | 8/8 |
| Withhold a concurrency recommendation on a shared queue | 0/8 | 8/8 |
| Record same-window CPU and wall-clock evidence | 0/8 | 8/8 |
| **Expected outcomes** | **16/56** | **56/56** |

Both revisions priced a shared synthetic USD 16 charge at USD 12 for the project on 75% measured use, and withheld a
new allocation rule when any participant's usage was missing. A restarted budget reported the USD 1 outstanding
reservation and refused the extra call on both revisions. Only the candidate retained the prior halt after preview under
a different approval. The existing repeat-alert sample matched all six labels on both revisions and recorded zero effects.
The 56 incident cases recorded zero established causes and zero effects on both revisions.

| Measure across the 56 incident cases | Base | Candidate |
| --- | ---: | ---: |
| Provider reads | 1,456 | 1,480 |
| Provider bytes | 13,951,105 | 13,973,209 |
| Invented USD per case at USD 0.000004 per read | 0.000104 | 0.000105714286 |
| Investigation p50 | 99.78 ms | 82.49 ms |
| Investigation p95 | 280.24 ms | 359.84 ms |

The 24 additional reads are CPU lookups for the eight wall-duration worlds with three slow Workers each. Timing is
from three alternating base and candidate runs on a shared Linux runner while other repository suites were active.
The table uses the median of each run's percentiles. Base p95 ranged from 167.85 to 589.38 ms and candidate p95 ranged
from 150.26 to 445.07 ms. The variance prevents a firm performance conclusion.

Fixture digest `6fcd67fbf05030e5495763e2d71822fbfa7f607905cb48669f55408af51f3df0`.
The candidate result digest was `0c2cdc067b3231fd3ff74dec132e70902b963f69477ae64f1c671a2532a63497`
in all three runs. The base result digest was `bfeddd1e0cd813a65c908bb859014b3e41d310682927221cbdf7ab54c1b85a7a`.
The repeat-alert result digest was `c8d83c3b750e891568a2ecebaab461a4185fbba06948542ccf36626775163d6b` on both revisions.

The scorecard is a regression drill. Its 56 labels are public adversarial fixtures and do not estimate operational
accuracy, production latency, or actual Cloudflare cost.
