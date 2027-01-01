# Session E handoff

Metrics, health, events, cost, incidents and supervised automation (issues 75, 76, 77, 78, 84; epics 53, 57; related model issues 39, 40, 41, 46).

**Everything here ran on invented data. Nothing is qualified, no Cloudflare account was read, and no issue was submitted.**

The [shadow monitoring follow-up](shadow-follow-up.md) records the current evidence rules, concurrent shadow decisions, benchmark method and remaining qualification requirements for issues #75, #76, #77, #78, #84 and #126.

The [incident evidence and patrol durability report](incident-evidence.md) records the current follow-up on deployment attribution, latency, and failed patrol publication. It includes the synthetic results and operator recovery steps.

## Prerequisites

Everything that this branch needs from the other sessions is on `main` (`862463b`).

## Wave 7

Two lines of work. The connector part is on `cf/w7-e-durable-monitoring` and does not depend on the other. The Python part is a stack of draft pull requests: 141, 142, 144, 145, 147, 148, in this order.

| Files | Use |
| --- | --- |
| `automation/store.ts` | one file for one environment of one project. Receipts, leases, halt, budget and patrol, for several processes |
| `automation/engine.ts`, `automation/autonomy.ts` | a start ends only by a receipt with its own fence. A halt of one process stops all |
| `cost/budget.ts` | `BudgetGuard(policy, store)` shares one budget and keeps it over a restart |
| `cost/charges.ts` | hours without a report, overlapping rows, and a range for sampled usage |
| `docs/data-policy.md` | pairing (141), data quality (142), state of rights (144), exported registers (145) |
| `docs/adaptation.md` | import of session A's routing measurements (147), bounded trials (148) |

**Use of the store.** `new MonitorStore(path, { project, env })`. The rest is as shown under Wave 6, and `BudgetGuard` takes the store as well.

**Weak points found and repaired.** Each was reproduced on `main` first, and has a test.

- A process that was refused a request wrote a receipt under the same name. That ended the crashed run of another process, so the effect could have been repeated, and cleaning up deleted the start.
- The store took two starts of one request, and a start under an outdated lease.
- Two observers overwrote each other's cases. Now the slower one drops its round, reads what the other stored and goes on (`another_observer_was_faster`).
- Another project with the same target names could use the same file.
- A restart refilled the budget and forgot that it was shut down.
- A halt of one process was not seen by another until it restarted.
- A change of the policy while the start was being written did not stop the run.
- A round that could not see a known cause led to a second draft for the same incident.
- Usage of one hour counted as the complete cost of a day, and overlapping rows were paid twice.

**Behaviour to know.**

| Situation | What happens |
| --- | --- |
| Crash during an effect | Nobody runs that runbook there again until a person decides. The lease expires by itself |
| Disk full, or a file that cannot be read | Halt `ledger`. What was written stays |
| Clock set back | Limits hold until the clock has caught up |
| Clock runs ahead | Nothing is deleted: age counts from the newest receipt |
| Retention | At least two days, and every start without an end until a person has decided after it |
| Backup | `store.copyTo(path)`. The copy opens halted, because what came after it is missing. Only a decision made after it was opened makes it work |
| File from Wave 6 | Refused with `memory_of_other_form`. No such file is in use |
| Content | Receipts hold names of runbooks and targets, digests, times and codes. No log text, no message, no credential |

**Measured** on 100,000 invented receipts for 200 targets, on a shared machine with 4 cores: first look after a start 1.1 s, lookup p95 4.2 ms, and 4.5 ms while another process writes. A write takes 1.2 ms (p95). One receipt needs about 690 bytes. A patrol that restarts before every round gives the same digests as one that never stops. The four patrol windows give the same results as on `main`.

Limits: a change by hand to an old receipt of another target is found at the next start or by `verify`, not at once. When a person ends a halt in one process, the others stay halted until each gets its own decision.

Everything is simulated. No live service, bill or log was read, repairs stay disabled, and issue 84 still needs independent windows.

## Wave 6

Branch `cf/w6-e-specialist-library`, from `862463b`.

| Files | Use |
| --- | --- |
| `automation/store.ts` | one private local file for receipts, leases, the halt and what the patrol follows. It is no operational ledger: `ledger.ts` still hands receipts over |
| `automation/watch.ts` | what a round could see: coverage, age of the oldest data, each dependency, cost anomalies. Every number is known, unknown or unavailable |
| `automation/patrol.ts` | goes on after a restart, and has limits on what it remembers |
| `src/gefi_model/knowledge/` | `library`, `assembly`, `products`, `drill`; more in `catalogue`, `datasets`, `tabular`, `offer`. See `docs/data-policy.md` |
| `src/gefi_model/adaptation/` | `evidence` (`gefi-model portfolio-decide`), `proposals`. See `docs/adaptation.md` |
| `src/gefi_model/experience/library.py` | duplicates, rejected lessons, regressions. See `docs/lesson-review.md` |

**Use of the store.**

```ts
const store = new MonitorStore("/private/folder/monitor.db", { project, env });
const autonomy = new Autonomy(runbooks, scope, decisions, store);
const engine = new Engine({ ...parts, autonomy, receipts: store, leases: store });
const patrol = new Patrol({ ...parts, autonomy, register: new CaseRegister(), memory: store });
```

- A restart ends no halt, forgets no case and repeats no message or draft. After a restart, read `patrol.last`: that round may not have been delivered.
- A damaged file halts with `ledger` and is left as it is until a person decides. Only a decision made after the damage was noticed counts. A halt that could not be stored is told as `halt_not_stored` and stored again at the next look. A missing file is reported as `started_without_memory`.
- A receipt, halt, lease or patrol record that was changed or removed by hand is found. Someone who may write the file can also make a new one that fits, so this is no signature.
- `prune` keeps at least two days, and every start without an end that nobody has judged since.
- At most 200 cases are followed. A stable case makes room, an open one never does, and then people are told `too_many_cases`.
- Good windows do not count across a pause of more than two hours (`rounds_missed`). A third relapse gives `keeps_coming_back`.

**A weak point found and repaired:** a run that crashed was forgotten after one day, because the engine only read the receipts of that day. Now it blocks the next run until a person decides, however old it is. The test for it fails without the repair.

**Read by sessions B and F** (agents, no independent acceptance). All seven findings held and are repaired with tests: an old decision could end a halt after damage, a halt that was not stored went unnoticed, a removed halt was not found, a licence could be read by asking about another time, evidence could carry a newer revision, objections did not change the revision, and unchecked knowledge was not a problem.

**Repairs stay disabled.** Nothing here can change anything outside its own file, and `effects` is always 0.

**For other sessions.** Session F: seven new schemas need names in `ownership.toml` (`specialist-card`, `specialist-assembly`, `data-product-terms`, `comparison-supplement`, `version-terms`, `offer-evidence`, `improvement-proposal`), and `Offer` now answers `version_terms_missing` until a rights officer has decided about a version, and `knowledge_not_checked` until something answers for its knowledge. Session A: `portfolio-decide` reads the comparison table as it is, and the supplement carries what the table lacks.

## Wave 5

Branch `cf/w5-e-financial-intelligence`, from `3a1b415`. It has a cloud part and a Python part.

| File | Use |
| --- | --- |
| `metrics/analytics.ts` | use of processor time and memory against a limit, backlog level and direction, database activity, coverage of all declared services. Each number is known, unknown or unavailable, and only a measured zero is a zero |
| `incident/impact.ts` | compares errors before and after a deployment with services that the deployment cannot have touched |
| `cost/analysis.ts` | `ruleFromUsage` divides a shared bill by measured use. One project without a measurement blocks it |
| `automation/patrol.ts` | follows cases over many rounds: watched, verifying, stable, relapsed. It checks proposals, writes local drafts, tells people and halts |
| `src/gefi_model/knowledge/` | `catalogue`, `datasets`, `tabular`, `status`, `encryption`. See `docs/data-policy.md` and `docs/drive-import.md` |
| `src/gefi_model/adaptation/` | `portfolio`, `improvement`. See `docs/adaptation.md` |

**Repairs stay disabled.** `Patrol` holds no writer and no runbook. A proposal is at most `for_a_reviewer`. A claim that automation repaired something halts it. Recovery needs two full good windows that do not overlap, and a person closes the case.

A case that falls apart keeps both parts, and a cause that is found later gives a new draft.

**A rollback is offered only when errors rose after the deployment and only there.** If another service could not be measured, the finding is `not_compared` and no rollback is offered. A database, dependency or permission fault right after a harmless deployment no longer leads to one.

**Changes to rules that existed before.**

- Two sources that contradict each other about the active version no longer name a cause.
- A dependency with failing calls of its own is no longer named as the origin.
- Session B's review found five weak points in the automation, and all five are repaired: false actions and values that are not numbers now close the gate. The start of a run is written before the effect. Limits are read from the receipts and hold for a new process. A request is checked for expiry again right before the effect. An empty coverage list halts, and unknown deployments hold changes.

`ReceiptPort` has a method `past`. Wave 6 has a durable adapter for it.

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

**Wave 6, observed on this branch:** the type check, the generated files, the build and the tests of sessions A to F pass. `ruff`, `mypy` and the schema check are clean. Every Python test that ran passed. Three of them need more of the product repository than a shallow clone has: full history, older commits, or checked-out files. Each passed on a clone that had them. Tests with real model runtimes, `pypdf` and a local PostgreSQL were skipped.

**Wave 5, observed on its own branch:** all 192 tests of E pass and none is skipped. All suites of the connector together: 1328 passed, 5 skipped. The strict type check, the generated files and the build pass. On the Python side 1843 tests passed and 132 were skipped, most of them because the product repository is not available. `ruff`, `mypy` and the schema check are clean.

**Wave 4:** A scratch script broke 193 single conditions in the new files, one at a time. The first run found 56 that the unit tests did not notice. After more tests, 12 were left: exact limits of a time window, conditions that another line repeats, and one that only the scenario sets notice. Tests for two of them were added. The script is not in the repository.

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

## Shadow windows over several rounds (simulated)

```bash
node connectors/cloudflare/tests/E/patrol-run.ts 3
node connectors/cloudflare/tests/E/patrol-run.ts 4
```

60 cases in each window, 6 for each category: misleading correlation, delayed telemetry, unavailable resource, conflicting evidence, revoked permission, wrong proposal, recovery, relapse, false claim of a repair, and quiet.

| | Window 3 | Window 4 |
| --- | --- | --- |
| Cases, rounds | 60, 135 | 60, 135 |
| As labelled, first run | 57/60 | 60/60 |
| As labelled, now | 60/60 | 60/60 |
| Wrong cause named, now | 0 | 0 |
| Cause named in faulty worlds | 41/47 | 41/47 |
| Effects | 0 | 0 |

The three misses of window 3 each named a wrong cause. They led to the two new rules above. Window 4 was generated after commit `7b66052` froze the rules. **These windows are not an independent qualification.** One author wrote the worlds, the labels and the rules, and window 4 has the same patterns with other numbers. In the other faulty worlds no cause was named, which the labels allow when the evidence misleads.

### Windows 5 and 6: restarts and sight

```bash
node connectors/cloudflare/tests/E/patrol-run.ts 5
node connectors/cloudflare/tests/E/patrol-run.ts 6
```

72 cases in each window, 6 for each category: restart with an open case, during recovery and during a halt, damaged memory, missing memory, repeated alerts and rounds, stale data, dependency, cost anomaly, repeated failure, pause, and quiet. Each case runs on a real file that is closed and opened again.

| | Window 5 | Window 6 |
| --- | --- | --- |
| Cases, rounds | 72, 264 | 72, 264 |
| As labelled, first run | 70/72 | 70/72 |
| As labelled, now | 72/72 | 72/72 |
| Wrong cause named | 0 | 0 |
| Effects | 0 | 0 |

**The four misses were wrong labels, and the labels were changed.** When only the endpoint checks are missing and nothing fails, there is no incident. The round tells people `dependency_not_observable` instead, and the label now says so. The rules were not changed after the first run. Both windows were made at the same time by the author of the rules, so neither is an independent check.

Windows 3 and 4 still give 60/60.

## Bad answers of the provider (simulated)

```bash
node connectors/cloudflare/tests/E/reliability.ts
```

Seven kinds of failure at 10, 50 and 100 % of the answers, with 12 faulty and 36 well services in each cell. A faulty service was never called healthy (0 of 252), and a well one was never called sick (0 of 756). The price is that a well service often cannot be called healthy: at 10 % bad answers between 17 and 30 of 36 still are.

## Not done, and known limits

- `not_run`: live reads, entitlement checks, real latency and cost, a reviewer's labels, scheduled operation. The store was tested with a killed process, not with a power failure.
- `cf_health` can call a Worker `healthy` only with a sample interval in every row and an owned health endpoint. Session A added `avg { sampleInterval }` to its query, but Cloudflare documents that field for another dataset. The provider's schema must confirm it before a live query. Without it the answer is `unknown`.
- The contract has no state for a wrong configuration (sent as `degraded` with the reason `configuration_mismatch`) and no group field in a metric sample, so `metric: "status"` is refused.
- The queries in `metrics/templates.ts` cover more than the register of pull request 91 (memory, wall time, queue operations). They need its review before `invoke` can use them.
- Database errors as a metric exist only in Cloudflare's SQL API, which the register does not list. They are reported as unavailable. The incident rules find database errors in logs, and logs have no approved source yet.
- `unavailable`: Google Drive (no connector in this session), the registers behind the claimed 168 proposals and 140 extensions, database errors (no permitted route).
- Encryption is detected from the system's mount and device information. This was tested with invented files only.
- `Patrol` keeps its cases in memory when it gets no `memory`.
- Financial tables: a whole table in thousands instead of units, and a corrected closing price without its high, pass every check. `gefi-model data-quality-drill` shows both.
- Session F's review of b2571c8 had seven findings. All held and are repaired with tests: data checks without a tenant, uncited sources, unmeasured services in the rollback check, mock evidence that could be kept, erased rows after a renewed right, long ancestries, and rounded totals. This was no independent acceptance.
- `knowledge/offer.py` answers the one question of the marketplace read model of session F (pull request 111).
- `status.release_terms` supplies session C's retrieval library (pull request 113), except for a workspace, which research sources do not have. The product's own list has 92 models, which was checked at `61d787a`. It lists no proposals or extensions.
- `cf_cost` always refuses: bills need an authorized source, and an estimate needs usage rows and confirmed rates. All prices in the tests are invented.
- `cf_events` refuses logs and traces until a redacted export is approved.
- Seven of the nine queries use fields that the public documentation did not confirm (the five-minute time dimension, and wall time). A query is sent only if the provider's settings list all its fields.
- Health targets, budgets and spike limits have no defaults or are proposals. An owner has to set them.

## Escalation and rollback

The dataset store gets two new tables. Older code then refuses to open it, so keep a copy from before the upgrade.

A person is needed when a cause is not named, a permission or dependency is involved, recovery is unconfirmed, or automation halts (`halted_*`). A halt ends only with a newer decision and returns to `observe`.

Rollback: close the pull request. No resource exists. Only tests of other sessions import these folders, and `createHandlers` works as before without the new `monitoring` part.

## Next

1. Session F: name the seven new schemas in `ownership.toml`.
2. A person: decide where the monitoring file lives and who may read it. Then grants behind `createHandlers({ monitoring })` (session B).
3. An authorized person: export the registers of proposals and extensions with their stable IDs. `specialist-library --registers` reads them.
4. A rights officer: decide about sources and versions. Until then every real specialist stays disabled.
5. An independent person: incident cases and labels, written without looking at `tests/E/generate.ts` or `tests/E/patrol-cases.ts`.
6. Someone with an approved account: confirm the sample interval field. Owner of the operational ledger: decide on a field for provider calls.

## Shadow action review

[Configuration, replay and rollback](shadow-review.md) covers scoped case evidence, calendar holds, budget previews and review-only GitHub handoff. The added controls keep independent qualification and any production execution separate.

The [incident corroboration scorecard](incident-scorecard.md) records synthetic competing causes, runtime read overhead,
queue and charge evidence, and restart checks for budget and repeated alerts.
