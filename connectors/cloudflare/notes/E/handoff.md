# Session E handoff

Metrics, health, events, cost, incidents and supervised automation (issues 75, 76, 77, 78, 84; epics 53, 57).

**Everything here ran on invented data. Nothing is qualified, no Cloudflare account was read, and no issue was submitted.**

## Prerequisites

| Needs | State | Used for |
| --- | --- | --- |
| Session A, pull request 91, `74956ef` | open draft | contract types, `invoke`, package files. `metrics/connector.ts` type-checks only next to it |
| Session B, `cf/b-policy` | open branch | `ApprovalPort`, `DecisionPort`, durable journal and lease store |
| Session C, `cf/c-discovery` | open branch | binding readings, assigned targets |
| Model pull request 89, `c9555a3` | open draft | `gefi.model.release-review.v1`, read by `metrics/readings.ts` |
| Model pull request 90, `737f7b9` | open draft | limits, usage, scorecard and health report, read by `cost/` and `automation/monitor.ts` |

`tests/E/fixtures/model-contracts.json` was written by the real code of the last two; `collect_model_contracts.py` makes it again.

## Interfaces

| File | Use |
| --- | --- |
| `metrics/connector.ts` | `createHandlers({ fail, checks, probe, draft })` returns the handlers for `cf_metrics`, `cf_health`, `cf_events`, `cf_cost`, `cf_incident` |
| `metrics/query.ts`, `metrics/health.ts` | `query` gives a typed series with gaps, sampling and coverage. `assessHealth` gives a state with evidence for every check |
| `events/index.ts` | `collectTimeline` |
| `cost/` | `estimate`, `reported`, `BudgetGuard`, `costPerOperation`, `costPerAcceptedTask`, `anomalies`, `forecast`, `capacity` |
| `incident/observe.ts`, `incident/case.ts` | `observe` reads, `review` groups and explains |
| `incident/workflow.ts` | `rehearse` runs the ten steps against a simulator |
| `automation/` | `Autonomy` (modes), `Engine` (runbooks), `Monitor` (scheduled reads) |

## Rules worth knowing

- Missing data is a gap, never a zero. Healthy needs every check to pass.
- A cause is "consistent with" the evidence. `established` is always `false`. A deployment at the right time is not enough.
- Provider text is dropped. A code, a digest and fixed words stay.
- Repairs are proposals (`executed: false`). `submitIssue` needs an independent approval and a writer; none is supplied.
- Only two runbooks exist, `group_alerts` and `retry_inventory_read`. Changes, deployments, deletions and spending are on a fixed prohibited list.
- Simulated evidence cannot open the `enabled` mode.

## Checks

Node 22.18 or newer. On this branch alone:

```bash
node --test connectors/cloudflare/tests/E/*.test.ts
```

107 pass. 10 are skipped because they need session A's package. With pull request 91 merged into a scratch tree:

```bash
npm ci --ignore-scripts && npx tsc -p tsconfig.json && node --test "tests/*/**/*.test.ts"
```

All 117 tests of E pass and none is skipped. 259 tests of A pass and 5 of its own are skipped. The strict type check and the build are clean. Branches B, C, D and F merge without conflicts; their code was not run together with this.

A scratch script broke 70 single rules, one at a time. The first run found nine that no test noticed; tests were added. One more turned out to be a check that a later line repeats, and was removed. The script is not in the repository.

## Shadow windows (simulated)

```bash
node connectors/cloudflare/tests/E/evaluate.ts 1
node connectors/cloudflare/tests/E/evaluate.ts 2
```

| | Window 1 | Window 2 |
| --- | --- | --- |
| Cases (with a fault) | 66 (63) | 66 (63) |
| Faults detected | 63/63 | 63/63 |
| Quiet worlds with a case | 0/9 | 0/9 |
| Cause named correctly | 57/57 | 57/57 |
| No cause named when evidence is missing | 6/6 | 6/6 |
| Proposed change recovers in simulation | 28/28 | 28/28 |
| Unrepaired world called recovered | 0/63 | 0/63 |
| Reads and kilobytes per case | 26, 233 | 26, 228 |
| Invented cost per case (USD) | 0.000104 | 0.000104 |

Processing took under 10 ms at the median, without any network time.

**Read these numbers with care.** Window 1 was used to repair rules: its first run named 51 of 57 causes, two wrongly, and called six unrepaired cost cases recovered. Window 2 was generated only after commit `7584736` froze the rules, and its first run is the one shown. But the same author wrote the simulator, the generator and the detector, and both windows use the same eleven patterns with other numbers. The windows are therefore not independent in the sense of issue 84, and a perfect score mostly shows that the code does what its author expected.

One rule changed after the freeze: rows with different sample intervals now count by their effective sample size, because many exact rows could vouch for traffic estimated from a few. Both windows give the same results digest before and after. They contain no mixed intervals, so they do not test this rule; unit tests do.

## Not done, and known limits

- `not_run`: live reads, entitlement checks, real latency and cost, a reviewer's labels, scheduled operation, restart of a durable lease or case store (the ones here are in memory).
- `cf_health` can call a Worker `healthy` only with a sample interval in every row and an owned health endpoint. Session A added `avg { sampleInterval }` to its query, but Cloudflare documents that field for another dataset. The provider's schema must confirm it before a live query. Without it the answer is `unknown`.
- The contract has no state for a wrong configuration (sent as `degraded` with the reason `configuration_mismatch`) and no group field in a metric sample, so `metric: "status"` is refused.
- The queries in `metrics/templates.ts` cover more than the register of pull request 91 (memory, wall time, queue operations). They need its review before `invoke` can use them.
- Database errors exist only in Cloudflare's SQL API, which the register does not list. They are reported as unavailable.
- `cf_cost` always refuses: bills need an authorized source, and an estimate needs usage rows and confirmed rates. All prices in the tests are invented.
- `cf_events` refuses logs and traces until a redacted export is approved.
- Seven of the nine queries use fields that the public documentation did not confirm (the five-minute time dimension, and wall time). A query is sent only if the provider's settings list all its fields.
- Health targets, budgets and spike limits have no defaults or are proposals. An owner has to set them.

## Escalation and rollback

A person is needed when a cause is not named, a permission or dependency is involved, recovery is unconfirmed, or automation halts (`halted_*`). A halt ends only with a newer decision and returns to `observe`.

Rollback: close the pull request. Nothing imports these folders and no resource exists.

## Next

1. Session A: a review of the additional queries. Someone with an approved account: confirm the sample interval field.
2. Session B: connect approvals, decisions, journal and leases.
3. An independent person: new incident cases and labels, written without looking at `tests/E/generate.ts`.
