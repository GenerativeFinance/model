# Financial specialist monitoring

The installed Python package provides a shadow monitor with local, private SQLite state. Every report has
`integration: mock` and `qualifies: nothing`. There is no dispatcher or live route switch.

## Inputs and approval

- A feed names its tenant, specialist and exact model version and artifact digest, product Git revision,
  feature definition, detector revision, target definition and prediction horizon. A different feed requires
  a different store.
- An operator signs `MonitorPolicy`. It fixes the UTC window origin and width, label delay, classification cutoff,
  alert cooldown, reference evidence digest, feature and regime distributions, required cohorts, sample floors and
  upper limits. These values belong to the approved policy revision. The broker grant binds that exact policy digest,
  authenticated caller and session, approved product revision and dedicated shadow scope.
- `Forecast` records the feature and release digests available at prediction time, a declared feature bucket,
  asset, region, regime, probability in basis points, maturity and optional cost in microdollars.
  `Outcome` records a separate binary label with its own data and release digests, availability time and revision.
  Source bytes, free-form descriptions, prompts and provider identifiers are outside the input contract.
- The host supplies a current rights check for each exact `Source` descriptor and calls the monitor from trusted
  code. The monitor asks for rights at ingestion and before releasing a decision. A withdrawn source denies
  reporting. Evidence that is still readable after its declared expiry can be counted as stale and contributes
  no prediction score.
- An optional fallback requires a pre-existing, independent review signed by a reviewer named in the current grant,
  bound to this feed and to exact verification evidence. If it is unavailable or expired, degradation proposes
  abstention. A normal window after degradation records that independent reinstatement review is still required.

Treat provider bucket assignment, forecast-time availability and label finality as upstream attestations. The
local monitor validates their declared clocks and digests, and the host rights port must confirm the admitted
descriptors. Real mappings, thresholds, permissions and reinstatement decisions require independent approval.

## What the receipt measures

A report covers one closed, aligned window of prediction event times. It scores labels only after
`maturity + label_delay` and only when their release and receipt are available. A revised outcome can create
a new receipt for that window while the previous receipt stays immutable. No correction can change the forecast's
feature record or the original receipt time. The report retains aggregate counts, policy and input commitments,
decision time, cohorts and proposals. Individual predictions, label values, features and credentials do not enter
the decision receipt.

| Signal | Denominator or boundary |
| --- | --- |
| Missing inputs | Forecasts with absent probability or feature bucket |
| Coverage shortfall | Mature predictions without a usable score, divided by eligible predictions |
| Out-of-distribution rate | Available feature buckets with no reference mass |
| Feature and regime shift | Total variation against the signed reference histograms |
| Classification error | Incorrect classifications among scored outcomes |
| Calibration | Absolute probability/observed residual aggregated in ten fixed probability bins and divided by scored outcomes |
| False positives | Positive classifications among valid observed negatives |
| Stale evidence | Forecasts with an expired feature or eligible label source |
| Cost | Mean reported microdollars for forecasts with measured costs |

Sample floors apply separately to forecasts, mature labels and observed negatives. A failed sample floor yields
`unknown`. Any known breach makes the verdict degraded. A healthy verdict requires the aggregate and every approved
slice to have sufficient data and stay within bounds. A signed asset, region or regime slice can flag deterioration
that is diluted in the aggregate. Feature buckets and regimes are inputs while the monitor detects changes in their
distribution. It does not infer a cause or estimate the behavior of an untracked population.

### Enhanced forecast reliability

Set `Cohort.reliability` in a newly signed policy and bind a new grant to its digest to enable these controls.
Set the expected forecast count and per-half sample floor separately for each tracked cohort. Existing policies
and receipts without this field retain their original wire representation and digest.

| Additional signal | Denominator or boundary |
| --- | --- |
| Forecast arrival shortfall | Forecasts below expected volume, divided by the signed expected count |
| Label shortfall | Eligible predictions lacking a fresh, available label, divided by eligible predictions |
| Abstention | Forecasts with fresh feature data and an absent probability, divided by received forecasts |
| Brier score | Mean squared probability error among scored outcomes, in basis points |
| Within-window regime transition | Total variation between the first and second halves of the forecast window, each normalized over fresh regime observations |

Enhanced policies score only forecasts with a reported feature bucket, a probability and fresh feature and label
evidence. The missing-input count tracks absent feature buckets. Explicit abstentions can still receive labels.
A regime break can breach even when the pooled histogram matches the reference. If either half misses its sample
floor, the transition is unknown. The half-window comparison measures distribution change and has no inferred
cause or forecast of future change.

`reliability.status` summarizes predictive quality. It is unknown when evidence is stale, coverage breaches its
approved limits, or there are too few scored outcomes or negatives. A known operational issue such as a label
outage or regime break can still produce a degraded overall verdict. A source rights denial withholds the entire
receipt, including on replay. A late release or admitted correction can change the next receipt for a closed
window. All earlier receipts retain the scores and timestamps published at their original evidence cutoff.

### Operational health and qualification hold

Session 17 owns the monitoring modules and runbook under `src/gefi_model/ops` and the specialist monitoring
tests and benchmark under `tests/isolation`. The follow-up addresses [#273](https://github.com/GenerativeFinance/model/issues/273)
and uses the existing receipt and cooldown design associated with [#126](https://github.com/GenerativeFinance/model/issues/126).

Opt in with `MonitorPolicy.qualification` (an exact `Source` pin) and `Cohort.operational` on at least the
aggregate cohort. Sign the new policy and bind the broker grant to its digest. Legacy observations, policies,
and report bodies retain their original canonical representation, and historical decision rows stay immutable.
An operational feed also pins the policy revision that produced its forecasts. A change to that revision
creates a different feed identity, so observations from the two producing policies cannot share the same store.

Attach `RunTelemetry` to an attempt with the existing forecast identifier and separate host-attested evidence.
A failed call or deliberate abstention has no probability. A reviewed answer records whether it contained
unsupported claims, while an unreviewed answer leaves that field null. Costs continue to include paid
unsuccessful calls. Features, outcome releases, and telemetry each require current source rights; telemetry
that expires contributes to missing coverage. The atomic ingest still requires a prediction to precede its
outcome. This interface covers the existing binary forecast feed and measurements present when the attempt
is admitted. Delayed claim reviews are outside this telemetry contract.

| Signal | Denominator or boundary |
| --- | --- |
| Telemetry shortfall | Forecast attempts without fresh call telemetry, divided by received attempts |
| Slow calls | Fresh calls over the approved latency boundary, divided by fresh calls |
| Peak memory | Largest reported KiB across fresh calls after the sample floor |
| Failed calls and call abstentions | Each outcome's count divided by fresh calls |
| Review shortfall | Unreviewed answers divided by fresh answered calls |
| Unsupported claims | Independently flagged answers divided by fresh reviewed answers |

Supply a trusted `qualification_current(policy, now)` adapter. It resolves the exact approved feed and policy,
the pinned qualification source and the current validity of its independently approved evidence. Withholding,
revocation, expiry, an unavailable adapter, or a negative lookup suspends the proposed route even when
statistical scores remain healthy. The monitor separately checks the source rights for the qualification pin.
The signed policy, broker grant, source and fallback validity deadlines constrain publication. A deadline that
passes during publication rolls back the decision. A denied observation source withholds the entire result.

An investigation contains a status, affected cohorts and their breached or unknown signals, and a proposed
investigation or review task. The report's policy and input digests preserve the audit link. For example, an
operational incident may report `qualification="current"`, `verdict="degraded"`, `proposal="abstain"` and
`investigation.status="suspended"` with a minority cohort's slow calls and unsupported claims as breaches.
Every report is still mock evidence. After any committed degradation, replaying an earlier healthy window
returns a current reinstatement review requirement while retaining the original receipt. Use
`Decision.newly_recorded` with the receipt digest when consuming alert records. The monitor emits no notification
or change request on its own and has no promotion, retraining, financial execution, or reinstatement interface.

Reproduce the operational comparison in separate processes to measure peak memory independently.

```bash
uv run pytest -q tests/isolation/test_specialist_health.py tests/isolation/test_specialist_monitoring.py
PYTHONPATH=tests uv run python tests/isolation/benchmark_specialist_health.py --legacy
PYTHONPATH=tests uv run python tests/isolation/benchmark_specialist_health.py
```

Each arm appends 50,000 binary attempts and 50,000 outcomes over five windows and reopens against an
independently retained head. The operational arm exercises slower calls, failed calls, assessed unsupported
claims, withheld qualification evidence, and recovery. The legacy arm provides an observation-count and
storage comparison. The following measurements come from two separate processes on a shared Linux x86-64
host with Python 3.12.14 while the repository tests were running. Median and maximum use five decisions per arm.

| Measure | Legacy | Operational |
| --- | ---: | ---: |
| Median / maximum decision | 635.53 / 1,709.34 ms | 1,052.39 / 1,339.32 ms |
| Verified reopen / receipt replay | 3,955.07 / 731.93 ms | 3,289.77 / 1,387.85 ms |
| Peak process RSS | 33.54 MiB | 34.89 MiB |
| Store on disk | 64.00 MiB | 90.04 MiB |
| Repeated alerts after reopen | 0 | 0 |

The operational incident triggered one alert 59 fixture seconds after the first affected attempt, with
zero false alerts across three healthy fixture windows. A later qualification suspension was recorded during
cooldown and emitted no new alert. The shared-host timing samples do not establish a throughput gain.
Synthetic alarms and costs describe only the fixtures. Before a live pilot, obtain a
reviewed adapter for the existing qualification and rights registers, an approved telemetry producer and
claim reviewer, and independent approval of coverage and alert thresholds.

## Shadow operator drill

Use a private working directory outside the Git tree. Run these synthetic checks from the model checkout.

```bash
uv run pytest -q tests/isolation/test_specialist_monitoring.py
PYTHONPATH=tests uv run python tests/isolation/benchmark_specialist_monitoring.py
```

1. Bootstrap the existing authority ledger and a `MonitorStore` for exactly one feed. Save verified ledger
   head/time and the monitoring head outside both stores and outside any backup. Create the monitor with the
   current independently retained authority checkpoint and the signed policy.
2. Append at most 1,024 ordered observation revisions per transaction, with a forecast preceding its outcome.
   Retry the same bytes after uncertainty. An identical revision is a no-op, conflicting content is refused,
   and an out-of-order older correction cannot replace a newer outcome.
3. Evaluate the next closed window. In the drill, stable data and gradual drift below the approved limit produce
   healthy receipts. The next drift window triggers an abstention proposal and a receipt marked for a shadow alert.
   The abrupt regime shock is visible in the next receipt and the cooldown suppresses another alert. Recovered
   metrics still return `independent_review_required`. The output contains only aggregates and receipt digests.
4. Save the monitoring head independently after each accepted phase. Reopen using that head and the independently
   saved authority head and time. An identical evaluation reports `newly_recorded: false`. Use the receipt digest
   as the deduplication key when examining historical alerts. There is no outbox or external alert delivery.
5. Exercise shutdown, revoke a grant or restore an older shadow DB. A verified newer head prevents restoring
   the old snapshot, and current rights are checked even on a duplicate. Stop on `head_missing`,
   `monitor_checkpoint_missing`, authority failures, source denials or integrity errors. Resume only from state
   consistent with the independently retained note. A restored file cannot prove that newer history never existed.
   Do not replace the authority and its independent note from the same backup.

This adapter uses the existing operations SQLite durability, event-chain and broker authority primitives.
Shadow state is kept separately from the standard operations backup set. The caller must retain its independent
checkpoints and manage the shadow DB's backups. The default worktree remains free of runtime state.

### Deterioration and rollback drill

```bash
PYTHONPATH=tests uv run python tests/isolation/benchmark_specialist_deterioration.py --predictions-per-window 10000
```

The drill exercises six windows and reevaluates the closed window with delayed and revised labels. It checks a
stable control, a volatility-regime break hidden in pooled statistics, minority-market deterioration, missing and
revised labels, a forecast outage and recovered metrics. The drill verifies the reviewed fallback proposal, alert
cooldown and independent reinstatement requirement. It reopens against the independently retained heads and
requires the same receipt with no second alert. Clock rollback, revoked evidence and a restored older database
must each withhold a result and leave the monitoring head intact.

For operator rollback, retain the latest verified monitoring and authority heads outside the backup. Keep the
current state and receipts for review, confirm the compatibility of the artifact that will read them, and
reapprove the exact fallback evidence against the current rights and grant. A binary predating the enhanced
fields may refuse enhanced policies or receipts. Reopening historical state still requires the retained
checkpoints. The drill tests proposal, replay and refusal behavior inside the monitor. Applying a route change
or reinstating the original route remains a separate human-reviewed operation.

## Measured synthetic runs

The enhanced drill on Linux x86-64 and Python 3.12.14 recorded 114,000 observation revisions across six windows
and eight decisions. Each full window held 10,000 forecasts. The outage window held 2,000, and one full window
received 10,000 corrected outcomes.

| Enhanced drill measure | Result |
| --- | ---: |
| Decision latency, median / P95 of 8 decisions | 317.69 / 359.27 ms |
| Detection delay from first affected fixture event, regime break / minority deterioration / outage | 29 / 59 / 59 synthetic seconds |
| Revised scores visible after admission | Same synthetic second, at the next evaluation |
| Degraded / healthy decisions | 5 / 3 |
| Persisted alerts / false alerts | 2 / 0 of 3 healthy fixture decisions |
| Verified reopen / receipt replay | 1,504.64 / 303.41 ms |
| Peak process RSS / shadow database | 57.57 / 73.48 MiB |

After label arrival, the Brier score was 100 bps. The corrected label revision raised it to 8,100 bps and raised
the calibration error to 9,000 bps. The affected minority cohort scored 8,100 bps on Brier and had a 100% false
positive rate while the pooled error rate stayed at 12% in the focused regression. The outage and delayed-label
receipts carried unknown forecast reliability. Replayed decisions repeated zero alerts. These results describe
the deterministic fixtures. Estimating operational false-alert rates and forecasting reliability requires
representative, independently approved outcomes.

### Original monitor drill

Linux x86-64, Python 3.12.14. Five windows held 50,000 forecasts and 50,000 outcomes in total. The run shared the
machine with repository checks.

| Measure | Result |
| --- | ---: |
| Median decision for 10,000 predictions and their labels | 553.62 ms |
| First detection after the affected window's first synthetic prediction | 59 seconds for each of two degraded windows |
| False alarms | 0 of 3 healthy fixture windows |
| Persisted alerts | 1 across 2 degraded windows |
| Full verified reopen | 2,249.97 ms |
| Replay of the final decision | 682.14 ms, same receipt and no new decision |
| Process peak RSS | 33.71 MiB |
| Shadow database on disk | 64.02 MiB |

The fixture checks the alert logic and recovery path. The counts give no real false-alarm estimate or production
operating threshold. Store recovery verifies retained history, so its work grows with that history. Each decision
scans at most 100,000 predictions and checks at most 4,096 distinct evidence descriptors.

The product's public evidence register describes model provenance and evidence coverage at the pinned revision.
It supplies neither runtime outcomes nor approved monitoring thresholds. [Pinned GeFi evidence register](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/docs/financial/model-evidence-register.json#L1-L37)

The register also exists at inspected product main `f12a5ee394c9de6ccee896e7d6b2ba2d35013789`, with blob
`76b2e91c45775ccc983fa3ec2230d7b9bf8af3e4`. Its existence establishes catalogue provenance only. [Inspected GeFi evidence register](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/docs/financial/model-evidence-register.json#L1-L37)
