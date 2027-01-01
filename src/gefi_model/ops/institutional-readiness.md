# Institutional security and recovery assessment

Scope is the local model system at model main `699019d6e04992da2be629201796fd5bb1ca2e40` plus this change. The GeFi product stays read-only. Its pinned authority contract at `a81d26931d59006789e1157a0260df00c39da205` names `platform/apps/api` as the product control API and puts deterministic finance in `platform/packages/calc`. We verified the ADR blob against the model lock. This assessment exercises local controls using invented principals, data, and reviews. Product authorization and trading, training, and export rights still require evidence from their respective owners. [Pinned product authority](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/docs/architecture/ADR-0001-canonical-platform.md#L7-L22) · [Capability ownership](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/docs/architecture/ADR-0001-canonical-platform.md#L24-L39)

## Reproduce the assessment

On a host that supports the repository's private-file and restore primitives, run the following from the checked-out model repository. Use a private directory on the filesystem being assessed, outside any Git worktree. Keep any reports from real systems in approved storage. The drill uses only its own disposable children of the scratch directory.

```bash
scratch=$(mktemp -d /var/tmp/gefi-review.XXXXXX)
TMPDIR="$scratch" uv run python tests/isolation/institutional_review.py --scratch "$scratch" --samples 20 > assessment.json
```

The JSON records the tested model commit, individual test outcomes, a digest of those outcomes, drill counts, timings, escalation actions, and the unresolved controls. It omits subprocess output and data payloads. Treat skipped and unrun checks as missing evidence and retain the commit and runner environment with the result. `integration` is `mock` and `authorizes` is `false`.

| Control | Synthetic review evidence |
| --- | --- |
| Tenant separation and least privilege | Same dataset label in two tenants. Foreign results and cancellation requests are denied. A research inspection grant cannot fit a model, export the result, run an engineering test or submit a financial execution action. An independently denied parent blocks a derived result. |
| Independent review | An execution verdict only counts for its bound run. A revoked or expired capability record cannot be used. Replacing it requires a current, independently verified assessment for the exact new scope. Passing the gate produces a reviewable row with no authority to operate. |
| Emergency halt and escalation | A pending reservation is refused after a halt, including when a release changes the epoch before admission. The reservation refuses a busy event-store writer without queueing while it holds authority. An interrupted halt keeps resume blocked while attempts remain open. Integrity failures escalate to security and expected halts escalate to the duty operator. |
| Restore, withdrawal and interruptions | Restore to a new destination. A truncated audit log fails verification against its separately held checkpoint. Corrupted backups restore nothing. A killed restore can be retried. Recorded grant and data withdrawals survive restoration, and an interrupted research attempt resumes only from an eligible retained checkpoint. |

## Incident procedure

1. The duty operator engages the halt when authorization or audit integrity is uncertain. Use the existing `ops halt` command under the operator procedure. Record its sequence and exact time outside the state being investigated. Restrict access to suspect data and logs. Verify that every bound worker stopped and that the event ledger closed each attempt. A closed attempt alone cannot establish that its external worker exited.
2. Escalate failed or unknown integrity checks to the independent security reviewer. Preserve the affected generation, the trusted checkpoint from outside that generation, and the redacted refusal codes. Route degraded runtime and ordinary halted states to the duty operator. The triage codes in the report are guidance for the operator’s incident channel.
3. For an interrupted halt, keep new work withheld and repeat the halt reconciliation. A release must name the current halt and carry a valid operator signature. Restore into an empty destination with the independently retained backup digest and current trust heads. Verify revocations and grant epoch before signing a fresh release. Retire a compromised capability record and verify a separately reviewed replacement bound to the exact model, purpose, data, and current rights.
4. Require the independent reviewer to replay a withheld action and verify the corresponding refusal, the applicable control records, and the absence of an accepted result. Keep the system halted while worker termination, audit history, or source rights remain unknown. [Existing operator commands](../../../docs/runbook.md)

## Unresolved controls register

| Control | Responsible role | Evidence needed |
| --- | --- | --- |
| Operator identity and key custody | Security operations | Real identity binding, independent approver enrollment, key rotation and compromise rehearsal. |
| Independent checkpoint retention | Security operations | Separately controlled immutable retention and a rollback drill showing that a restored host cannot supply its own checkpoint. |
| Guest containment and worker termination | Runtime owner | An approved host and sandbox with measured stop confirmation on real workers, including unreachable workers. |
| Source rights and product boundaries | Research and product owners | Approved tenant datasets, live revocation and export checks, and product-verified denial of unauthorized financial operations. |
| Custody and independent capability review | Independent reviewer | Custodian-held final evaluation, exact assessment and review bindings, and an independent replacement drill. |
| Backup media and host-loss recovery | Operations owner | Real backup media, separately retained credentials and checkpoints, and a timed host-loss recovery with data-loss accounting. |
| Incident notification and delivery | Operations owner | Named on-call roles, evidence retention, and a witnessed notification and handoff exercise. |

Whole-ledger verification is performed by health and audit checkpoints. The run admission fence holds the authority writer only across the event reservation and uses the same lock order as backup. A busy event writer causes a refusal rather than delaying the halt behind an event-store wait. At higher history volumes, measure verified archival segments and suffix verification against checkpoints held by an independent operator. Require exact replay of retained projections, revocation and monotone authority time before adopting an alternative. Keep independent anchors and fail-closed behavior in the comparison.

## Shared-workspace measurements

Each series used 20 samples on Linux, with signed mock grants and separate temporary SQLite files per size. The checkpoint verifies the whole authority ledger. The fence measurement enters the guarded writer transaction with no event reservation. Full reservation includes health checks and the event write. It grows the event ledger across samples.

| Registered grants | Checkpoint median / p95 | Fence median / p95 | Full reservation median / p95 |
| ---: | ---: | ---: | ---: |
| 0 | 0.17 / 1.00 ms | 0.12 / 0.18 ms | 31.15 / 68.98 ms |
| 100 | 5.06 / 7.66 ms | 0.22 / 1.09 ms | 20.42 / 45.31 ms |
| 1,000 | 44.76 / 67.02 ms | 0.21 / 0.47 ms | 73.13 / 96.34 ms |

The authority drill passed 22 checks. The recovery drill passed 21 and restored its small synthetic state in 97 ms. One event written after the backup was lost, while the independent register preserved the recorded withdrawals. Two independent-test executions requiring host namespaces were unavailable here. This measurement is for the local drill and makes no service recovery commitment. The workspace network denied access to the authorized Drive folder, so the review used public product contracts and synthetic fixtures.
