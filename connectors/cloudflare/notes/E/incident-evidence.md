# Incident evidence and patrol durability

Refs #75, #76, #77, #78, #84 and #126. This follow-up compares against model commit
`59b3665228520b40cd794d520a2095be311fb071`. Provider data and patrol execution in this report are synthetic.

| Signal | Evidence used for investigation |
| --- | --- |
| Worker traffic and errors | Pair the same resource and bucket boundaries. Contradictory counts withhold the onset timestamp. Missing buckets remain a coverage gap. |
| Worker latency and CPU | Health uses wall-clock duration p99. CPU time p99 remains a separate usage metric. A failed or unsupported duration read leaves latency unknown. Percentiles are evaluated per bucket. |
| Queue backlog and service health | Compare backlog depth and oldest message age under the queue's scope. Use fresh probes, active release, and required binding and dependency checks to judge readiness. |
| Cost and billing | Keep scoped usage anomalies distinct from reported charges. Shared or unavailable billing evidence cannot supply a project charge. A cost anomaly calls for checking allocation and budget with the owner. |
| Deployment and logs | Require a single nearby deployment and a fully serving version to attribute an error cohort. Count only sanitized errors observed inside that deployment's serving interval. The next deployment ends the interval. Clip delayed tails and withhold version attribution for overlapping gaps, split traffic or missing version tags. |

The impact comparison marks a deployment undetermined when another deployment falls inside either before/after window.
Incident drafts include sanitized revision aliases, and the evidence digest binds the related deployment observations.
A historical release can still explain an incident after it has been superseded. A rollback proposal requires supported version
evidence for the deployment currently serving all traffic. The proposal reviewer also checks the exact active version,
the compatible target evidence and the remaining approvals. All remediation output remains a proposal.

## Operator steps after a monitoring interruption

1. Reopen the tenant's private SQLite store. Verify its retained receipt chain, lease and halt state before restarting
   observations. Preserve the same request identities and the persisted patrol record.
2. Check the last durable patrol round and its cooldown history. A competing observer that loses the write reloads the
   winning record. Each observer admits one round at a time and refuses an overlapping request.
3. Treat a ledger halt as a failed publication. A round whose memory write failed returns no case drafts or
   undurable escalations. Retain the last committed case state and obtain an independent decision before resuming.
4. Correlate deployment aliases, scoped control services and matching time buckets. Recheck incomplete logs after
   ingestion and resolve provider failures with an approved read. Keep investigation and review output local pending
   the required publication and execution approvals.

The fixtures include a superseded deployment whose later logs still name the old version, split traffic and an incomplete
log interval, high wall-clock latency with low CPU, a failed duration read, a scoped cost anomaly near a harmless release,
overlapping observers, and interruption before a durable patrol write.

## Reproduce the synthetic checks

```sh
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

The two incident windows detected 126 of 126 labelled faults and opened zero cases in 18 quiet worlds. All 114 nameable
causes were ranked first, and all 12 evidence-limited worlds abstained. The tests used 26 reads per world at the fixture
price of USD 0.000004 per read. Investigation p95 was 97.9 ms and 237.6 ms on the shared runner. All 336 supervisor
scenarios and 144 restart-patrol cases matched their labels. Those rehearsals recorded zero effects.

The read-only GeFi pin `a81d26931d59006789e1157a0260df00c39da205` was checked for the probe contract.
Liveness requires a successful status and Boolean `ok`. Readiness requires consistent HTTP status, Boolean `ok`,
role and named check states. [GeFi liveness](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/cloudflare_health.py#L32-L48) ·
[GeFi readiness](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/cloudflare_readiness.py#L53-L64)

Live dataset entitlement, billing provenance, approved private storage, and independent incident and shadow review remain
qualification dependencies. The fixtures establish regression coverage.

## Receipt lookup and restart benchmark

The private SQLite benchmark seeds 50 targets and reads the same ordered receipt digests from both revisions. A first
lookup after reopening includes the journal-chain check. The full verification column measures a separate call to
`verify()`, including receipts, halts, leases, budget and patrol state.

| Receipts | SQLite bytes | Follow-up first lookup | Follow-up warm p95 | Follow-up full verification |
| ---: | ---: | ---: | ---: | ---: |
| 1,000 | 716,800 | 116–266 ms | 3.9–25.4 ms | 68–286 ms |
| 10,000 | 6,651,904 | 619–842 ms | 37.8–38.7 ms | 1.53–1.79 s |
| 100,000 | 66,449,408 | 2.88–4.60 s | 97.6–132.0 ms | 5.38–14.00 s |

In the same two runs at 100,000 receipts, baseline warm p95 was 88.9–119.1 ms and full verification took 4.15–5.47 s.
Both revisions verified the same 100,000 rows, with 2,000 returned per lookup. Timing varies on a shared runner.
The benchmark uses Node 22.24.0 and synthetic receipt histories. Restart behavior, competing observers and one durable
handoff are checked separately by the functional tests.
