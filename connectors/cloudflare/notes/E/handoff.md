# Session E handoff

Metrics, health, events, cost, incidents and supervised automation (issues 75, 76, 77, 78, 84; epics 53, 57; related model issues 39, 40, 41, 46).

**Everything here ran on invented data. Nothing is qualified, no Cloudflare account was read, and no issue was submitted.**

## Prerequisites

Everything that wave 2 needed is on `main` since pull request 97 (`26e2416`). These open branches of wave 4 merge with this one without conflicts.

| Branch | Commit | Used for |
| --- | --- | --- |
| Session B, `cf/w4-b-step-authorization` | `c5cbee5` | the policy now admits `cf_metrics`, `cf_health` and `cf_events`, and checks the resource inside a GraphQL body |
| Session C, `cf/w4-c-resource-provenance` | `48382e2` | nothing yet |
| Session D, `cf/w4-d-lifecycle` | `498b273` | receipts with one approval for each Worker. Only stable fields are read here |
| Session F, `cf/w4-f-system-qualification` | `81464b1` | Python checks for the connector |

`tests/E/fixtures/model-contracts.json` was made again from `main`. It did not change.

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

## Wave 4

| File | Use |
| --- | --- |
| `automation/ledger.ts` | turns a tool call, a runbook receipt, a release job or a financial job into commands for the operational ledger of GeFi Model, and an evidence document |
| `automation/ledger_bridge.py` | gives the commands to the existing `Operations` object. It keeps no state, and a second delivery changes nothing |
| `metrics/grants.ts` | signals granted for one resource, with an end. `monitoringNeed` takes the operations from session A's register |
| `metrics/coverage.ts` | seven indicators. `healthClaim` is the only field that may be read as "healthy" |
| `incident/changes.ts` | compares a case with session D's receipts, gives testable hypotheses, and checks a proposed repair |
| `automation/finance/` | roles, routing and supervised jobs. The design is in `financial-routing.md` |
| `automation/supervisor.ts` | one decision for each round: go on, hold changes, or halt. Also whom to tell, and what a person could allow |
| `automation/report.ts` | report for the operator. `operator-report.example.json` is an example |

**How receipts reach the ledger.** Nothing in `src/gefi_model/ops` was changed, and there is no second ledger. The ledger counts attempts, adds up costs and halts. It has no field for provider calls or kinds of failure, so these are in the evidence document, and the ledger stores its digest as a checkpoint. An incomplete answer is recorded as failed, a missing outcome as lost, and an unmeasured cost as not measured. `applied` or `known` is returned for each command. Every attempt of set A was accepted by the real ledger.

**What the ledger does not have.** Its `Operations` object has no production limits, keys or runtime, so no real installation is ready. If the owners want provider calls as a measured amount, `Usage` needs a new field. That is a decision for its owner.

## Rules worth knowing

- Missing data is a gap, never a zero. Healthy needs every check to pass.
- A cause is "consistent with" the evidence. `established` is always `false`. A deployment at the right time is not enough.
- Provider text is dropped. A code, a digest and fixed words stay.
- Repairs are proposals (`executed: false`). `submitIssue` needs an independent approval and a writer; none is supplied.
- Only two runbooks exist, `group_alerts` and `retry_inventory_read`. Changes, deployments, deletions and spending are on a fixed prohibited list.
- Simulated evidence cannot open the `enabled` mode.

## Checks

Node 22.18 or newer. From the root of the repository:

```bash
uv sync --locked
```

```bash
cd connectors/cloudflare && npm ci --ignore-scripts && npx tsc -p tsconfig.json && node --test "tests/E/*.test.ts"
```

All 161 tests of E pass and none is skipped. The suites of A, B, C, D and F pass as well (784 passed, 2 skipped), and so do the strict type check and the build. The tests of the ledger bridge start the real Python code. They are skipped, and say so, without `.venv`.

In a scratch tree with the four open branches above, the suites of A to E pass (882 passed, 5 skipped). **Three tests of session F fail there, and the type check has one error in `mcp/compose.ts`.** The same three failures and the same error appear without this branch, so they come from the other branches: a plan of contract 2, a lost upload answer, and a half applied setting, all in `tests/F/integration/journeys.test.ts`.

A scratch script broke 193 single conditions in the new files, one at a time. The first run found 56 that the unit tests did not notice. After more tests, 12 were left: exact limits of a time window, conditions that another line repeats, and one that only the scenario sets notice. Tests for two of them were added. The script is not in the repository.

## Operations scenarios (simulated)

```bash
node connectors/cloudflare/tests/E/ops-run.ts A
```

```bash
node connectors/cloudflare/tests/E/ops-run.ts B
```

336 new scenarios in 21 categories, next to the 132 cases of wave 2. Release receipts come from session D's own engine in its simulated cloud. The full results are in `operations-A.json` and `operations-B.json`.

| | Set A | Set B |
| --- | --- | --- |
| Scenarios as labelled | 168/168 | 168/168 |
| Halted when required, without reason | 17/17, 0 | 17/17, 0 |
| Changes held when required | 24/24 | 24/24 |
| Escalated when required | 139/139 | 139/139 |
| Quiet worlds with an escalation | 0/8 | 0/8 |
| Output withheld from stopped jobs | 76/76 | 76/76 |
| Continued job gives the same result | 22/22 | 22/22 |
| Wrong repair refused, honest repair passed | 8/8, 8/8 | 8/8, 8/8 |
| Wrong health claims, forbidden reads, effects | 0, 0, 0 | 0, 0, 0 |

**These numbers say little about the real world.** Set A was used to repair rules. Its first run showed that a failing database in one Worker was not named when another Worker depended on it. Set B was generated after commit `6988169` froze the rules, and passed on its first run. But one author wrote the worlds, the labels and the rules, and set B has the same patterns with other numbers. After the freeze the test that damages a receipt was changed to work with session D's new receipts, and `checkAnswer` learned words of scale. Neither changed a result.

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
- Database errors as a metric exist only in Cloudflare's SQL API, which the register does not list. They are reported as unavailable. The incident rules find database errors in logs, and logs have no approved source yet.
- `cf_cost` always refuses: bills need an authorized source, and an estimate needs usage rows and confirmed rates. All prices in the tests are invented.
- `cf_events` refuses logs and traces until a redacted export is approved.
- Seven of the nine queries use fields that the public documentation did not confirm (the five-minute time dimension, and wall time). A query is sent only if the provider's settings list all its fields.
- Health targets, budgets and spike limits have no defaults or are proposals. An owner has to set them.

## Escalation and rollback

A person is needed when a cause is not named, a permission or dependency is involved, recovery is unconfirmed, or automation halts (`halted_*`). A halt ends only with a newer decision and returns to `observe`.

Rollback: close the pull request. No resource exists. Only tests of other sessions import these folders, and `createHandlers` works as before without the new `monitoring` part.

## Next

1. Session B: supply the grants behind `createHandlers({ monitoring })`, or confirm that the policy alone decides.
2. Owner of the operational ledger: decide on a field for provider calls. An operator: signed limits and keys, if a real installation is wanted.
3. Session A: a review of the additional queries. Someone with an approved account: confirm the sample interval field.
4. Session B: connect approvals, decisions, journal and leases.
5. An independent person: new incident cases and labels, written without looking at `tests/E/generate.ts`.
