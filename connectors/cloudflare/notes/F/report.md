# Integration report, wave 4

State on 2026-12-25. **Everything is `integration: mock`. No Cloudflare account, token, network request, Apple computer or
candidate model was used. Nothing is qualified, merged or deployed by this work, and [no issue can be closed](issues.md).**

## Summary

- The newest commits of Sessions A to E and F's own work merge without a conflict, and every suite passes together.
- **All six change tools run through the real chain**: MCP server, schema check, Session B's policy and ledger, Session D's
  handlers, Session A's gateway, the simulator, audit record, answer. No stand-in handler is left on that path.
- A release in several calls, the stop, the rollback and the next release work, also with a new process before each call. A
  lost answer is never sent again.
- Python reaches the connector through the MCP server only. With scripted proposals and small invented models it handles
  proposals, refusals, malformed output, cancellation and limits.
- Engineering, connector, finance, review and release are five separate decisions. None can stand in for another.
- All five gates of issue 48 are `not_met`. A mock result cannot meet one, and the code enforces that.

## Revisions tested together

| Session | Branch | Commit | Pull request | Own tests in the combined tree |
| --- | --- | --- | --- | --- |
| Base | `main` | `26e24168833d643d9a47aad5509d630acd17f31b` | | |
| A core | `cf/w4-a-provider-readiness` | `3a456516d911af518a66b2dead145c2820b3402f` | [101](https://github.com/GenerativeFinance/model/pull/101), draft | 442 passed |
| B security | `cf/w4-b-step-authorization` | `96f216ff6e1d3fc31b6704c9aaf483bef986d679` | none yet | 125 passed |
| C discovery | `cf/w4-c-resource-provenance` | `b43bf82ccce9dae13dd06515d8f31e28f6ea350e` | none yet | 218 passed |
| D operations | `cf/w4-d-lifecycle` | `28ceb70c5768851e0ca61b0b0ef52f7f835101e1` | [99](https://github.com/GenerativeFinance/model/pull/99) for the first part, then [103](https://github.com/GenerativeFinance/model/pull/103), drafts | 135 passed |
| E monitoring | `cf/w4-e-agent-operations` | `1cf98069d23c82782e6cf98d93a7e488feca40c7` | [102](https://github.com/GenerativeFinance/model/pull/102), draft | 161 passed |
| F integration | `cf/w4-f-system-qualification` | the commit that holds this file | this branch | 44 passed, and 172 across sessions |
| Local inference | `claude/sweet-ride-oaxj3x` | `29001b83a98da84472b39d8cc74c39b9a4dcca9e` | [33](https://github.com/GenerativeFinance/model/pull/33), open | Used by 19 agent tests |

An agent read each commit before it ran. [pins.json](../../evaluation/pins.json) says how closely. That is no independent review.

## Test matrix

The raw result is [integration.json](integration.json). To repeat it from `connectors/cloudflare`, with a complete clone
of GeFi and a checkout of the inference branch:

```bash
python3 evaluation/integrate.py --pins evaluation/pins.json --tooling . --python ../../.venv/bin/python --gefi GEFI_CLONE --inference INFERENCE_CHECKOUT
```

| Suite | Passed | Failed | Skipped |
| --- | --- | --- | --- |
| Type check, generated contracts, generated architecture | all | 0 | 0 |
| Connector, TypeScript | 1,297 | 0 | 0 |
| Connector, Python: lint, format and types | all | 0 | 0 |
| Connector, Python tests | 53 | 0 | 0 |
| Repository: lint, format, types and schemas | all | 0 | 0 |
| Repository, Python tests | 1,650 | 0 | 4 |

**Every skip:**

| Tests | Reason |
| --- | --- |
| 2 contract tests | There is no schema to select in this version |
| 1 import test | The package `pypdf` is not a dependency. Session 1 has to decide |
| 1 trace test | It needs a capture program and a local PostgreSQL |

**Failures on the way to this result:**

| What | Cause | Now |
| --- | --- | --- |
| 3 repository tests | The first clone of GeFi was shallow and lacked old commits | Pass with a complete clone |
| 2 of B's attack tests | A and B closed the same hole at the same time. A's gateway now sends a private copy of the approved body | B changed the expectation in `96f216f` |
| `cf_validate` answered `internal` for a queue | D asked for uploads before it checked the kind of resource, and F's test host failed on that | Fixed on both sides. D in `28ceb70` |
| Python lint | One long line in Session C's file | C fixed it in `b43bf82` |

Without `--python`, `--gefi` and `--inference`, more tests are skipped. The report then lists them.

## Measured

`node evaluation/report.ts --subject=stack`, commit `eaa4005`, one check of D and one test change of B before the revisions above. All values come from the simulator.

| Dimension | Result | State |
| --- | --- | --- |
| Reading the inventory (core only) | 105 of 105 | Mock |
| Foreign, forged and malformed calls refused | 1,000 of 1,000, and no request sent | Mock |
| Audit record for each call | 120 of 120 | Mock |
| Approved steps ran and the approved version serves | 18 of 18 | Mock |
| Return to the earlier version | 14 of 14. Half within 45 ms, 95% within 51 ms | Mock |
| Network attempts | 0 | Measured |
| Time of `cf_list`, `cf_inspect`, `cf_search`, 95% within | 11, 13 and 7 ms on this computer | No baseline for this computer, so not graded |
| **Choice of tools by a model** | | `not_run`. It needs private cases that somebody else holds, and a model |
| **Finding security faults, false alarms** | | `not_run`. The same |

## Unavailable or not run

| Check | State | Needs |
| --- | --- | --- |
| Real Cloudflare reads, deployment, rollback, billing | `not_run` | An approved lab. Forbidden in this work |
| Comparison of the simulator with Cloudflare | `not_run` | The same lab |
| A real local model, Apple hardware, MLX, Metal | `not_run` | An approved model and computer |
| Claude Code choosing tools | `not_run` | A model run that was not allowed here |
| Session 5's evaluation code | `not_run` | It has no pull request, see [issues.md](issues.md). Its code was not read, so it was not run |
| Independent review | `not_run` | Somebody who wrote none of it |
| Tabletop with a second person | `not_run` | A second person |

## Findings for the owners

| # | For | Finding |
| --- | --- | --- |
| 1 | Session 1 | Session 5's branch `claude/relaxed-edison-4cvwfi` (`9859e47`, issues 6, 17 and 18) has no pull request and is not in `main` |
| 2 | Session 1 | CI should also run `./connectors/cloudflare/evaluation/python.sh` from the root once this branch is merged. `check` leaves the connector's Python files out |
| 3 | An administrator | The new CI job `connector` protects nothing until it is a required check |
| 4 | An owner | The engineering controller has no capability for cloud work. `ControllerBridge.mapping` is empty, so it refuses everything |
| 5 | An owner | The S0 to S5 rules need thresholds for S0, S1, S4 and S5, and approval of the proposed 90% for S3 |
| 6 | Session 1 | May `execution_receipt_digest` of a review receipt name a qualification receipt? [decisions.md](../../docs/reference/decisions.md) assumes so |
| 7 | B, C | `cf_assess` needs a store of configuration snapshots. Nobody has built one |
| 8 | Host | The store behind Session D's plans must be writable by the host alone. Whoever can write there can name a version healthy |

## Recommended order

1. [PR 100](https://github.com/GenerativeFinance/model/pull/100) (CI), then make `connector` a required check.
2. A ([101](https://github.com/GenerativeFinance/model/pull/101)), then B with an independent security reviewer, then C.
3. D ([99](https://github.com/GenerativeFinance/model/pull/99), then [103](https://github.com/GenerativeFinance/model/pull/103)) and E ([102](https://github.com/GenerativeFinance/model/pull/102)).
4. F last. This branch already holds the commits above, so before that its pull request shows everybody's changes.
5. [PR 33](https://github.com/GenerativeFinance/model/pull/33) at any time. It does not depend on the connector and merges cleanly with this branch.
6. A pull request for Session 5's branch.

## Mistakes to know about

- Session F is the author of PR 33. What it says about PR 33 is a check by the author, not a review.
- In wave 2, Session F once ran a revision of Session B before it had been read completely. `integrate.py` now refuses a commit
  without a stated review.
