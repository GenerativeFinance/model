# Shadow monitoring evidence and restart follow-up

The audit started at `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476`. The current connector already had health checks, incident ranking, local drafts, simulated recovery, SQLite receipts and a restartable patrol. This follow-up exercises those paths with synthetic evidence and tightens the boundaries where evidence is incomplete, inconsistent or out of scope.

| Issue | What changed | What still needs evidence |
| --- | --- | --- |
| [#75](https://github.com/GenerativeFinance/model/issues/75) | Check alignment by resource, period and bucket before using paired request and error counts. Hold deployment attribution when a comparison cohort is missing or contradictory. Charge timeline exports and planned reads against the same snapshot call budget. | Confirm dataset dimensions, sampling and ingest delay under approved, read-only access. |
| [#76](https://github.com/GenerativeFinance/model/issues/76) | Deduplicate event deliveries by feed and resource, use the earliest observation with a consistent timestamp, and report conflicting payloads as missing evidence. Bind release log comparisons to the deployment and audit predictions to the affected resource and onset. | Confirm availability and completeness of time-stamped redacted exports from the account owner. |
| [#77](https://github.com/GenerativeFinance/model/issues/77) | Filter foreign usage and billing rows before validating and deduplicating visible rows. Conserve integer units under shared allocation, reject overlapping allocated intervals, and index seasonal baselines for sparse cost data. | Validate approved billing and rate provenance, shared allocation rules, and the difference between estimated and billed cost. |
| [#78](https://github.com/GenerativeFinance/model/issues/78) | Keep unrelated audit entries out of local incident drafts. Preserve a closed case across restart when stale observations are replayed. Send security findings to the security owner with read-only follow-up steps. | Independently review a redacted issue draft, the precise reviewed commit, and separate recovery evidence in an approved rehearsal. |
| [#84](https://github.com/GenerativeFinance/model/issues/84) | Add a proposed security surge rule behind complete scoped evidence. Exercise the existing supervisor with two synthetic sets. | Secure independently labelled windows and review against the phase 5 acceptance thresholds. |
| [#126](https://github.com/GenerativeFinance/model/issues/126) | Serialize shadow decisions with the same target lease and durable cooldown history. Recheck scope, mode, expiry, controller and lease before recording a prediction. Read lease, halt and patrol consistency checks in SQLite snapshots. | Confirm operator ownership, private storage durability and restart handling in the designated monitoring environment. |

## Proposed security threshold

Use two adjacent 30-minute windows ending at the analytics watermark. Require at least 20 unique blocked or challenged events for the watched resource, at least 15 more than the baseline, and at least three times the baseline. Coverage gaps overlapping the comparison, sampled or unknown completeness, and clock skew on scoped observations hold the signal. A tail that is still being ingested can begin at the comparison watermark. The rule only compares resources already mapped to watched service references. An approved mapping is needed to relate a zone-only export to a service.

The result describes observed security activity, with rule and route concentration still unknown. The security owner can compare redacted rule and route counts against request volume and look for false blocks. A proposed threshold is a starting point for an independent shadow review. No operating threshold was validated in this run.

## Reproduce the checks

```sh
uv sync --locked
npm --prefix connectors/cloudflare ci --ignore-scripts
npm --prefix connectors/cloudflare run check
./connectors/cloudflare/evaluation/python.sh

git worktree add --detach /path/to/baseline ba8182486fbc04d1fcf0ba896c5049e3fc1bb476
cd connectors/cloudflare
node --test 'tests/E/*.test.ts'
node tests/E/evaluate.ts 1 --errors
node tests/E/evaluate.ts 2 --errors
node tests/E/ops-run.ts A --errors
node tests/E/ops-run.ts B --errors
node tests/E/patrol-run.ts 5 --errors
node tests/E/patrol-run.ts 6 --errors
node tests/E/shadow-bench.ts /path/to/baseline/connectors/cloudflare
```

## Synthetic results

| Evaluation | Result |
| --- | --- |
| Incident windows 1 and 2 | 126/126 labelled faults detected, 126/126 opened cases overlapped a labelled affected resource, and 0/18 quiet worlds opened a case. These classification counts match the baseline. |
| Explanations | 114/114 nameable causes ranked first. In 12/12 evidence-limited worlds the diagnosis abstained. |
| Investigation latency | Median 23.4 ms and p95 44.1 ms in window 1. Median 14.3 ms and p95 43.9 ms in window 2. |
| Investigation cost | 26 reads per world at the fixture price of USD 0.000004 per read. USD 0.000104 per world and USD 0.000108952381 per detected fault after including reads in quiet worlds. |
| Supervision and restart | 336/336 supervisor scenarios and 144/144 patrol scenarios matched their labels. The supervisor and patrol rehearsals recorded zero effects. |

Diagnosis timing includes synthetic evidence retrieval and case classification. It excludes later simulated recovery. Byte accounting covers GraphQL payloads. Case precision here measures overlap with a labelled affected resource, with top-ranked cause measured separately. The fixtures share project authorship and the quiet controls are sparse. These results establish regression coverage. Live error rates and provider unit cost are unknown.

The SQLite benchmark used one private file per scale, 50 targets and 60 lookups after the first validated lookup. Baseline and candidate returned identical ordered receipt digests. Both verified the complete histories. Times were measured on a shared Linux host with Node v22.24.0.

| Receipts | SQLite bytes | Baseline / candidate first lookup | Baseline / candidate warm p95 |
| ---: | ---: | ---: | ---: |
| 1,000 | 716,800 | 77.4 / 65.0 ms | 1.6 / 4.3 ms |
| 10,000 | 6,651,904 | 521.1 / 351.9 ms | 6.5 / 12.2 ms |
| 100,000 | 66,449,408 | 3,489.6 / 4,196.8 ms | 136.7 / 203.0 ms |

The 100,000-receipt run reads 2,000 receipts per target. The original lookup query remains in use. Timings varied under shared load, so these runs establish output parity and observed latency only. On 1,001 sparse seasonal samples, p50 fell from 7.325 ms to 0.438 ms and p95 fell from 33.354 ms to 1.355 ms. The two versions returned the same anomaly, baseline and undecided count.

## Operator handoff

1. Retain the tenant-specific SQLite file and frozen input window when a deployment and error rise coincide. Check the same resource and complete before/after buckets, compare unaffected services, and capture missing or contradictory evidence explicitly.
2. Keep the redacted issue draft local until a person approves submission. Carry the incident generation, evidence digest and reviewed commit to the independent reviewer. Recheck recovery on two fresh windows. Close a case only after a person confirms recovery.
3. If an observation is interrupted, reopen the same private store. Inspect existing receipts and the lease before retrying. An unfinished run, damaged store or ambiguous prior effect requires human reconciliation.
4. An approved shadow rollout requires named data and incident owners, the permitted redacted exports, a scoped billing decision, and separately labelled calibration and held-out windows. Report coverage and abstention alongside precision, false-positive rate, latency and budget evidence. This change only supplies local synthetic evidence.

The read-only product reference was checked at `171e5a1cf71fa1853364b75b782c9d273582c167` for probe contracts. The product liveness check requires a successful status and Boolean `ok`. Readiness also requires consistent HTTP status, role and named check states. [GeFi liveness code](https://github.com/GenerativeFinance/gefi/blob/171e5a1cf71fa1853364b75b782c9d273582c167/platform/ci/cloudflare_health.py) · [GeFi readiness code](https://github.com/GenerativeFinance/gefi/blob/171e5a1cf71fa1853364b75b782c9d273582c167/platform/ci/cloudflare_readiness.py)
